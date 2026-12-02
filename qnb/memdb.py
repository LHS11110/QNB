"""In-memory relational store with write-behind persistence to PostgreSQL.

The app keeps using SQLite through ``store.database()``, but the database file lives on a tmpfs
(``QNB_DATABASE``, RAM) so every query runs at memory speed. All 160 request threads of the single
web process share it, and it survives a restarted gunicorn worker (not a container restart).

Durability comes from PostgreSQL — the one backend chosen by :mod:`dbbackend` (RDS or local):

* capture: triggers on every table append ``(table, rowid)`` to ``_qnb_changes`` inside the same
  transaction as the change, so rolled-back work leaves nothing behind;
* write-behind: a background thread flushes captured rows every ``QNB_FLUSH_INTERVAL`` seconds
  (default 0.5) into schema ``qnb_store`` (one table per SQLite table, keyed by ``_rowid``) and
  only then deletes the captured entries; while PostgreSQL is unreachable they simply wait;
* hydration: an empty memory (new container) is rebuilt from ``qnb_store`` — the SQLite DDL is kept
  in ``qnb_store._sqlite_schema`` so tables, indexes and triggers come back exactly;
* first start: if ``qnb_store`` is empty, the former on-disk SQLite database
  (``QNB_LEGACY_DATABASE``) is imported once, pushed to PostgreSQL and renamed ``*.imported-<time>``.

It also projects newly proven theorems to Neo4j (formerly the separate persistence service).
Work committed less than one flush interval before a crash of the whole container can be lost;
a normal shutdown flushes first."""

import atexit
import json
import logging
import os
import sqlite3
import threading
import time
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import psycopg
from psycopg import sql

from . import dbbackend, store
from .runtime import RequestError

LOG = logging.getLogger(__name__)
SCHEMA = dbbackend.SCHEMA
CHANGES = "_qnb_changes"
META = "_qnb_meta"
INTERNAL = ("sqlite_", "_qnb_")
CAPTURE_PREFIX = "_qnb_capture_"
BATCH = 500

_state = {"backend": None, "thread": None, "stop": threading.Event(), "last_flush": None,
          "last_error": None, "flushed_rows": 0, "source": None}
_flush_lock = threading.Lock()


def enabled():
    return os.environ.get("QNB_PERSISTENCE", "").strip().lower() == "postgres"


def _memory():
    db = sqlite3.connect(store.database_path(), timeout=30)
    db.row_factory = sqlite3.Row
    return db


def _pg_type(declared):
    """PostgreSQL column type for a SQLite declared type (SQLite affinity rules)."""
    t = (declared or "").upper()
    if "INT" in t:
        return "BIGINT"
    if any(k in t for k in ("CHAR", "CLOB", "TEXT")):
        return "TEXT"
    if "BLOB" in t or not t:
        return "BYTEA"
    if any(k in t for k in ("REAL", "FLOA", "DOUB")):
        return "DOUBLE PRECISION"
    return "NUMERIC"


def _user_tables(db):
    return [name for (name,) in db.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name") if not name.startswith(INTERNAL)]


def _columns(db, table):
    return [(r["name"], r["type"]) for r in db.execute(f'PRAGMA table_info("{table}")')]


def _from_pg(value):
    if isinstance(value, memoryview):
        return bytes(value)
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    return value


# ------------------------------------------------------------------ PostgreSQL mirror

def ensure_mirror(pg, mem):
    """Create / extend qnb_store tables to match the in-memory schema and record its DDL."""
    with pg.transaction():
        pg.execute("SELECT pg_advisory_xact_lock(48105003)")
        pg.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(SCHEMA)))
        pg.execute(sql.SQL("""CREATE TABLE IF NOT EXISTS {}._sqlite_schema (
            name TEXT PRIMARY KEY, type TEXT NOT NULL, tbl TEXT NOT NULL, ord INTEGER NOT NULL, sql TEXT NOT NULL)""")
                   .format(sql.Identifier(SCHEMA)))
        for table in _user_tables(mem):
            cols = _columns(mem, table)
            pg.execute(sql.SQL("CREATE TABLE IF NOT EXISTS {}.{} (_rowid BIGINT PRIMARY KEY)").format(
                sql.Identifier(SCHEMA), sql.Identifier(table)))
            present = {r[0] for r in pg.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_schema = %s AND table_name = %s",
                (SCHEMA, table))}
            for name, declared in cols:
                if name not in present:
                    pg.execute(sql.SQL("ALTER TABLE {}.{} ADD COLUMN {} {}").format(
                        sql.Identifier(SCHEMA), sql.Identifier(table), sql.Identifier(name), sql.SQL(_pg_type(declared))))
        pg.execute(sql.SQL("DELETE FROM {}._sqlite_schema").format(sql.Identifier(SCHEMA)))
        rows = mem.execute("""SELECT name, type, tbl_name, sql FROM sqlite_master
                              WHERE sql IS NOT NULL ORDER BY CASE type WHEN 'table' THEN 0 WHEN 'index' THEN 1 ELSE 2 END, rowid""")
        for ord_, r in enumerate(rows):
            if r["name"].startswith(INTERNAL) or r["tbl_name"].startswith(INTERNAL):
                continue
            pg.execute(sql.SQL("INSERT INTO {}._sqlite_schema VALUES (%s, %s, %s, %s, %s)").format(sql.Identifier(SCHEMA)),
                       (r["name"], r["type"], r["tbl_name"], ord_, r["sql"]))


def mirror_has_data(pg):
    row = pg.execute("SELECT to_regclass(%s)", (f"{SCHEMA}._sqlite_schema",)).fetchone()
    if not row[0]:
        return False
    return bool(pg.execute(sql.SQL("SELECT count(*) FROM {}._sqlite_schema").format(sql.Identifier(SCHEMA))).fetchone()[0])


def hydrate(pg, mem):
    """Rebuild the in-memory database from qnb_store (tables, rows with their rowids, indexes, triggers)."""
    ddl = pg.execute(sql.SQL("SELECT name, type, tbl, sql FROM {}._sqlite_schema ORDER BY ord").format(
        sql.Identifier(SCHEMA))).fetchall()
    mem.execute("PRAGMA foreign_keys = OFF")
    total = 0
    with mem:
        for name, kind, tbl, statement in ddl:
            if kind == "table":
                mem.execute(statement)
        for name, kind, tbl, statement in ddl:
            if kind != "table":
                continue
            cols = [c for c, _ in _columns(mem, name)]
            present = {r[0] for r in pg.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_schema = %s AND table_name = %s", (SCHEMA, name))}
            cols = [c for c in cols if c in present]
            select = sql.SQL("SELECT _rowid, {} FROM {}.{} ORDER BY _rowid").format(
                sql.SQL(", ").join(map(sql.Identifier, cols)), sql.Identifier(SCHEMA), sql.Identifier(name))
            placeholders = ", ".join("?" for _ in range(len(cols) + 1))
            names = ", ".join(['rowid'] + [f'"{c}"' for c in cols])
            with pg.transaction(), pg.cursor(name=f"hydrate_{name}") as cursor:  # server-side cursor: streamed
                cursor.execute(select)
                while True:
                    chunk = cursor.fetchmany(1000)
                    if not chunk:
                        break
                    mem.executemany(f'INSERT INTO "{name}" ({names}) VALUES ({placeholders})',
                                    ([_from_pg(v) for v in row] for row in chunk))
                    total += len(chunk)
        for name, kind, tbl, statement in ddl:
            if kind in ("index", "trigger", "view"):
                mem.execute(statement)
    return total


def flush_once(pg, mem, limit=BATCH):
    """Write captured changes to PostgreSQL; returns the number of rows written (0 = nothing pending)."""
    pending = mem.execute(f"SELECT seq, tbl, rid FROM {CHANGES} ORDER BY seq LIMIT ?", (limit,)).fetchall()
    if not pending:
        return 0
    last = pending[-1]["seq"]
    by_table = defaultdict(set)
    for row in pending:
        by_table[row["tbl"]].add(row["rid"])
    written = 0
    with pg.transaction():
        for table, rids in by_table.items():
            cols = [c for c, _ in _columns(mem, table)]
            if not cols:  # table dropped meanwhile
                continue
            marks = ", ".join("?" for _ in rids)
            rows = mem.execute(f'SELECT rowid AS _qnb_rowid, * FROM "{table}" WHERE rowid IN ({marks})', list(rids)).fetchall()
            present = set()
            if rows:
                target = sql.SQL("{}.{}").format(sql.Identifier(SCHEMA), sql.Identifier(table))
                all_cols = ["_rowid", *cols]
                upsert = sql.SQL("INSERT INTO {} ({}) VALUES ({}) ON CONFLICT (_rowid) DO UPDATE SET {}").format(
                    target, sql.SQL(", ").join(map(sql.Identifier, all_cols)),
                    sql.SQL(", ").join(sql.Placeholder() for _ in all_cols),
                    sql.SQL(", ").join(sql.SQL("{0} = excluded.{0}").format(sql.Identifier(c)) for c in cols))
                with pg.cursor() as cursor:
                    cursor.executemany(upsert, [tuple(r[c] if c != "_rowid" else r["_qnb_rowid"] for c in all_cols) for r in rows])
                present = {r["_qnb_rowid"] for r in rows}
            gone = sorted(rids - present)
            if gone:
                pg.execute(sql.SQL("DELETE FROM {}.{} WHERE _rowid = ANY(%s)").format(
                    sql.Identifier(SCHEMA), sql.Identifier(table)), (gone,))
            written += len(rids)
    with mem:
        mem.execute(f"DELETE FROM {CHANGES} WHERE seq <= ?", (last,))
    return written


# ------------------------------------------------------------------ capture

def install_capture(mem):
    with mem:
        mem.execute(f"CREATE TABLE IF NOT EXISTS {CHANGES} (seq INTEGER PRIMARY KEY, tbl TEXT NOT NULL, rid INTEGER NOT NULL)")
        for table in _user_tables(mem):
            for event, refs in (("INSERT", ("NEW",)), ("UPDATE", ("OLD", "NEW")), ("DELETE", ("OLD",))):
                name = f"{CAPTURE_PREFIX}{table}_{event.lower()}"
                body = " ".join(f"INSERT INTO {CHANGES} (tbl, rid) VALUES ('{table}', {ref}.rowid);" for ref in refs)
                mem.execute(f'CREATE TRIGGER IF NOT EXISTS "{name}" AFTER {event} ON "{table}" BEGIN {body} END')


def queue_everything(mem):
    with mem:
        for table in _user_tables(mem):
            mem.execute(f"INSERT INTO {CHANGES} (tbl, rid) SELECT ?, rowid FROM \"{table}\"", (table,))


# ------------------------------------------------------------------ Neo4j projection

def sync_graph(mem, limit=100):
    keys = store.PROOF_TABLES["theorems"]
    match = " AND ".join(f"t.{key} = json_extract(q.row_key, '$[{i}]')" for i, key in enumerate(keys))
    offset = mem.execute("SELECT sequence FROM proof_sync_offsets WHERE consumer = 'neo4j'").fetchone()
    rows = mem.execute(f"""
        SELECT q.sequence, t.* FROM proof_sync_queue q JOIN theorems t ON {match}
        WHERE q.table_name = 'theorems' AND q.sequence > ? ORDER BY q.sequence LIMIT ?
    """, (offset[0] if offset else 0, limit)).fetchall()
    if not rows:
        return False
    owners = defaultdict(list)
    for r in rows:
        owners[r["account_id"]].append({"id": r["node_id"], "name": r["name"], "hash": r["content_hash"],
                                        "path": r["path"], "dependencies": json.loads(r["dependencies"])})
    for owner, items in owners.items():
        store.project(owner, items)
    with mem:
        mem.execute("""INSERT INTO proof_sync_offsets VALUES ('neo4j', ?)
                       ON CONFLICT (consumer) DO UPDATE SET sequence = max(sequence, excluded.sequence)""",
                    (rows[-1]["sequence"],))
    return len(rows) == limit


# ------------------------------------------------------------------ lifecycle

def _set_meta(mem, key, value):
    with mem:
        mem.execute(f"CREATE TABLE IF NOT EXISTS {META} (key TEXT PRIMARY KEY, value TEXT)")
        mem.execute(f"INSERT INTO {META} VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value", (key, value))


def _get_meta(mem, key):
    try:
        row = mem.execute(f"SELECT value FROM {META} WHERE key = ?", (key,)).fetchone()
    except sqlite3.OperationalError:
        return None
    return row[0] if row else None


def _import_legacy(mem, legacy):
    source = sqlite3.connect(f"file:{legacy}?mode=ro", uri=True)
    try:
        source.backup(mem)
    finally:
        source.close()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    for suffix in ("", "-wal", "-shm"):
        path = Path(str(legacy) + suffix)
        if path.exists():
            path.rename(Path(f"{legacy}.imported-{stamp}{suffix}"))


def bootstrap():
    """Before the schema code runs: choose the backend and fill the memory database."""
    path = store.database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(_memory()) as mem:
        warm = _get_meta(mem, "backend")
        if warm:  # a restarted worker in the same container: memory (and any unflushed work) is intact
            _state["backend"] = dbbackend.use(warm)
            _state["source"] = "memory (warm restart)"
            LOG.info("In-memory store kept across worker restart (backend %s)", warm)
            return
    for suffix in ("", "-wal", "-shm"):  # a cold start never trusts leftovers
        Path(str(path) + suffix).unlink(missing_ok=True)
    backend = dbbackend.select()
    _state["backend"] = backend
    with closing(_memory()) as mem, closing(dbbackend.connect(backend.postgres_dsn)) as pg:
        mem.execute("PRAGMA journal_mode = WAL")
        legacy = Path(os.environ.get("QNB_LEGACY_DATABASE", "/data/qnb.sqlite3"))
        if mirror_has_data(pg):
            rows = hydrate(pg, mem)
            _state["source"] = f"{backend.name} PostgreSQL ({rows} rows)"
        elif legacy.exists() and legacy.resolve() != path.resolve():
            _import_legacy(mem, legacy)
            _state["source"] = f"legacy SQLite import ({legacy})"
            _set_meta(mem, "push_all", "1")
        else:
            _state["source"] = "empty"
        _set_meta(mem, "backend", backend.name)
    LOG.info("In-memory store ready from %s; persisting to %s", _state["source"], backend.label)


def start(interval=None):
    """After the schema code ran: mirror the schema, capture changes and start the flusher."""
    interval = float(interval or os.environ.get("QNB_FLUSH_INTERVAL", "0.5"))
    backend = _state["backend"]
    with closing(_memory()) as mem, closing(dbbackend.connect(backend.postgres_dsn)) as pg:
        ensure_mirror(pg, mem)
        install_capture(mem)
        if _get_meta(mem, "push_all") == "1":
            queue_everything(mem)
            with mem:
                mem.execute(f"DELETE FROM {META} WHERE key = 'push_all'")
        while flush_once(pg, mem):
            pass
        _state["last_flush"] = time.time()
    thread = threading.Thread(target=_run, args=(interval,), name="qnb-memdb-flusher", daemon=True)
    _state["thread"] = thread
    thread.start()
    atexit.register(shutdown)


def flush_now():
    """Flush everything pending (used at shutdown and by tests)."""
    with _flush_lock, closing(_memory()) as mem, closing(dbbackend.connect(_state["backend"].postgres_dsn)) as pg:
        total = 0
        while True:
            n = flush_once(pg, mem)
            total += n
            if not n:
                break
        _state["last_flush"] = time.time()
        return total


def _run(interval):
    pg = None
    graph_due = 0.0
    while not _state["stop"].is_set():
        try:
            if pg is None or pg.closed:
                pg = dbbackend.connect(_state["backend"].postgres_dsn)
            with _flush_lock, closing(_memory()) as mem:
                n = flush_once(pg, mem)
                _state["flushed_rows"] += n
                _state["last_flush"] = time.time()
                _state["last_error"] = None
                if time.time() >= graph_due:
                    try:
                        sync_graph(mem)
                    except (RequestError, sqlite3.Error) as error:  # Neo4j down: retry later
                        LOG.warning("Neo4j projection will retry: %s", error)
                        graph_due = time.time() + 10
            if n:
                continue  # more may be waiting
        except (psycopg.Error, sqlite3.Error, OSError) as error:
            _state["last_error"] = str(error).strip().splitlines()[0] if str(error).strip() else repr(error)
            LOG.warning("PostgreSQL write-behind will retry: %s", _state["last_error"])
            if pg is not None:
                pg.close()
            pg = None
            _state["stop"].wait(5)
            continue
        _state["stop"].wait(interval)
    if pg is not None:
        pg.close()


def shutdown(timeout=10):
    _state["stop"].set()
    thread = _state["thread"]
    if thread is not None:
        thread.join(timeout)
    try:
        flush_now()
    except (psycopg.Error, sqlite3.Error, OSError) as error:
        LOG.error("Final flush failed; pending changes remain in memory only: %s", error)


def status():
    backend = _state["backend"]
    pending = None
    try:
        with closing(_memory()) as mem:
            pending = mem.execute(f"SELECT count(*) FROM {CHANGES}").fetchone()[0]
    except sqlite3.Error:
        pass
    return {
        "enabled": enabled(),
        "backend": backend.name if backend else None,
        "backendLabel": backend.label if backend else None,
        "memory": str(store.database_path()),
        "loadedFrom": _state["source"],
        "pendingChanges": pending,
        "lastFlushAgo": round(time.time() - _state["last_flush"], 1) if _state["last_flush"] else None,
        "lastError": _state["last_error"],
    }
