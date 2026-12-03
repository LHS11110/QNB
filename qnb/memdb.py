"""In-memory relational store with write-behind persistence to PostgreSQL or MySQL.

The app keeps using SQLite through ``store.database()``, but the database file lives on a tmpfs
(``QNB_DATABASE``, RAM) so every query runs at memory speed. All 160 request threads of the single
web process share it, and it survives a restarted gunicorn worker (not a container restart).

Durability comes from the app database — PostgreSQL or MySQL (``QNB_PERSISTENCE``, see :mod:`appdb`)
on the one side chosen by :mod:`dbbackend` (RDS or local):

* capture: triggers on every table append ``(table, rowid)`` to ``_qnb_changes`` inside the same
  transaction as the change, so rolled-back work leaves nothing behind;
* write-behind: a background thread flushes captured rows every ``QNB_FLUSH_INTERVAL`` seconds
  (default 0.5) into the mirror (one table per SQLite table, keyed by ``_rowid``) and only then
  deletes the captured entries; while the database is unreachable they simply wait;
* hydration: an empty memory (new container) is rebuilt from the mirror — the SQLite DDL is kept
  in ``_sqlite_schema`` so tables, indexes and triggers come back exactly;
* first start on MySQL: if its mirror is empty, the PostgreSQL mirror of the same side (the data
  before the switch) is loaded and everything is written to MySQL; PostgreSQL is left untouched;
* first start ever: if the mirror is empty, the former on-disk SQLite database
  (``QNB_LEGACY_DATABASE``) is imported once, pushed to the database and renamed ``*.imported-<time>``.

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

from . import appdb, dbbackend, store
from .runtime import RequestError

LOG = logging.getLogger(__name__)
SCHEMA = appdb.SCHEMA
CHANGES = "_qnb_changes"
META = "_qnb_meta"
INTERNAL = ("sqlite_", "_qnb_")
CAPTURE_PREFIX = "_qnb_capture_"
BATCH = 500

_state = {"backend": None, "thread": None, "stop": threading.Event(), "last_flush": None,
          "last_error": None, "flushed_rows": 0, "source": None}
_flush_lock = threading.Lock()


def enabled():
    return bool(appdb.persistence())


def _memory():
    db = sqlite3.connect(store.database_path(), timeout=30)
    db.row_factory = sqlite3.Row
    return db


_pg_type = appdb.PostgresDialect.column_type


def _user_tables(db):
    return [name for (name,) in db.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name") if not name.startswith(INTERNAL)]


def _columns(db, table):
    return [(r["name"], r["type"]) for r in db.execute(f'PRAGMA table_info("{table}")')]


def _from_pg(value):
    if isinstance(value, (memoryview, bytearray)):
        return bytes(value)
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    return value


# ------------------------------------------------------------------ database mirror

def ensure_mirror(conn, mem, dialect=None):
    """Create / extend the mirror tables to match the in-memory schema and record its DDL."""
    d = dialect or appdb.current()
    with d.transaction(conn, lock=appdb.LOCK_MIRROR):
        d.create_namespace(conn)
        d.create_schema_table(conn)
        for table in _user_tables(mem):
            d.create_table(conn, table)
            present = d.columns(conn, table)
            for name, declared in _columns(mem, table):
                if name not in present:
                    d.add_column(conn, table, name, declared)
        d.execute(conn, f"DELETE FROM {d.table('_sqlite_schema')}")
        rows = mem.execute("""SELECT name, type, tbl_name, sql FROM sqlite_master
                              WHERE sql IS NOT NULL ORDER BY CASE type WHEN 'table' THEN 0 WHEN 'index' THEN 1 ELSE 2 END, rowid""")
        insert = f"INSERT INTO {d.table('_sqlite_schema')} (name, type, tbl, ord, {d.q('sql')}) VALUES (%s, %s, %s, %s, %s)"
        for ord_, r in enumerate(rows):
            if r["name"].startswith(INTERNAL) or r["tbl_name"].startswith(INTERNAL):
                continue
            d.execute(conn, insert, (r["name"], r["type"], r["tbl_name"], ord_, r["sql"]))


def mirror_has_data(conn, dialect=None):
    d = dialect or appdb.current()
    if not d.table_exists(conn, "_sqlite_schema"):
        return False
    return bool(d.execute(conn, f"SELECT count(*) FROM {d.table('_sqlite_schema')}").fetchone()[0])


def hydrate(conn, mem, dialect=None):
    """Rebuild the in-memory database from the mirror (tables, rows with their rowids, indexes, triggers)."""
    d = dialect or appdb.current()
    ddl = d.execute(conn, f"SELECT name, type, tbl, {d.q('sql')} FROM {d.table('_sqlite_schema')} ORDER BY ord").fetchall()
    mem.execute("PRAGMA foreign_keys = OFF")
    total = 0
    with mem:
        for name, kind, tbl, statement in ddl:
            if kind == "table":
                mem.execute(statement)
        for name, kind, tbl, statement in ddl:
            if kind != "table":
                continue
            present = d.columns(conn, name)
            cols = [c for c, _ in _columns(mem, name) if c in present]
            select = f"SELECT {d.ROWID}, {', '.join(map(d.q, cols))} FROM {d.table(name)} ORDER BY {d.ROWID}"
            placeholders = ", ".join("?" for _ in range(len(cols) + 1))
            names = ", ".join(['rowid'] + [f'"{c}"' for c in cols])
            for chunk in d.stream(conn, select):
                mem.executemany(f'INSERT INTO "{name}" ({names}) VALUES ({placeholders})',
                                ([_from_pg(v) for v in row] for row in chunk))
                total += len(chunk)
        for name, kind, tbl, statement in ddl:
            if kind in ("index", "trigger", "view"):
                mem.execute(statement)
    return total


def flush_once(conn, mem, limit=BATCH, dialect=None):
    """Write captured changes to the mirror; returns the number of rows written (0 = nothing pending)."""
    d = dialect or appdb.current()
    pending = mem.execute(f"SELECT seq, tbl, rid FROM {CHANGES} ORDER BY seq LIMIT ?", (limit,)).fetchall()
    if not pending:
        return 0
    last = pending[-1]["seq"]
    by_table = defaultdict(set)
    for row in pending:
        by_table[row["tbl"]].add(row["rid"])
    written = 0
    with d.transaction(conn):
        for table, rids in by_table.items():
            cols = [c for c, _ in _columns(mem, table)]
            if not cols:  # table dropped meanwhile
                continue
            marks = ", ".join("?" for _ in rids)
            rows = mem.execute(f'SELECT rowid AS _qnb_rowid, * FROM "{table}" WHERE rowid IN ({marks})', list(rids)).fetchall()
            present = set()
            if rows:
                d.executemany(conn, d.upsert_sql(table, cols),
                              [(r["_qnb_rowid"], *(r[c] for c in cols)) for r in rows])
                present = {r["_qnb_rowid"] for r in rows}
            gone = sorted(rids - present)
            if gone:
                d.delete_rows(conn, table, gone)
            written += len(rids)
    with mem:
        mem.execute(f"DELETE FROM {CHANGES} WHERE seq <= ?", (last,))
    return written


def copy_mirror(source_dsn, target_dsn, dialect=None):
    """Replace the target's mirror with the source's (same dialect), through a scratch SQLite copy."""
    import tempfile
    d = dialect or appdb.current()
    with tempfile.TemporaryDirectory() as tmp, closing(sqlite3.connect(Path(tmp) / "copy.sqlite3")) as scratch, \
            closing(d.connect(source_dsn)) as source, closing(d.connect(target_dsn)) as target:
        scratch.row_factory = sqlite3.Row
        hydrate(source, scratch, d)
        d.drop_mirror(target)
        if d.name == "postgres":  # the meta row lives in the dropped schema: recreate it empty
            d.create_namespace(target)
        d.create_meta(target)
        ensure_mirror(target, scratch, d)
        install_capture(scratch)
        queue_everything(scratch)
        while flush_once(target, scratch, dialect=d):
            pass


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
    dialect = appdb.current()
    with closing(_memory()) as mem, closing(dbbackend.connect(backend.app_dsn)) as conn:
        mem.execute("PRAGMA journal_mode = WAL")
        legacy = Path(os.environ.get("QNB_LEGACY_DATABASE", "/data/qnb.sqlite3"))
        source = dbbackend.postgres_migration_source(backend) if dialect.name == "mysql" and not mirror_has_data(conn) else None
        if mirror_has_data(conn):
            rows = hydrate(conn, mem)
            _state["source"] = f"{backend.name} {dialect.label} ({rows} rows)"
        elif source is not None:
            _state["pg_source"] = source
            with closing(appdb.POSTGRES.connect(source.app_dsn)) as pg:
                rows = hydrate(pg, mem, appdb.POSTGRES)
            _state["source"] = f"migrated from {source.name} PostgreSQL ({rows} rows)"
            _set_meta(mem, "push_all", "1")  # start() writes every row to MySQL
            LOG.warning("MySQL holds no QNB data yet: loaded %s rows from %s PostgreSQL to copy them over "
                        "(PostgreSQL is left as it is)", rows, source.name)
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
    with closing(_memory()) as mem, closing(dbbackend.connect(backend.app_dsn)) as conn:
        ensure_mirror(conn, mem)
        install_capture(mem)
        if _get_meta(mem, "push_all") == "1":
            queue_everything(mem)
            while flush_once(conn, mem):  # write everything before forgetting that it must be written
                pass
            with mem:
                mem.execute(f"DELETE FROM {META} WHERE key = 'push_all'")
        migrate_categorical(mem, backend)
        while flush_once(conn, mem):
            pass
        _state["last_flush"] = time.time()
    thread = threading.Thread(target=_run, args=(interval,), name="qnb-memdb-flusher", daemon=True)
    _state["thread"] = thread
    thread.start()
    atexit.register(shutdown)


CATDB_MARK = "catdb_migrated_from_postgres"


def migrate_categorical(mem, backend):
    """On MySQL, once: copy the categorical databases from PostgreSQL (the side the app data came
    from) unless MySQL already holds some. A marker in the app data (``app_secrets``) records that
    this ran, so databases deleted later are never brought back from PostgreSQL."""
    if appdb.current().name != "mysql":
        return
    if mem.execute("SELECT 1 FROM app_secrets WHERE name = ?", (CATDB_MARK,)).fetchone():
        return
    from . import catdb_mysql, catdb_store  # noqa: PLC0415
    if catdb_mysql.namespaces(backend.catdb_dsn):
        note = "kept: MySQL already held categorical databases"
    else:
        source = _state.get("pg_source") or dbbackend.postgres_migration_source(backend)
        if source is None:
            note = "nothing to copy"
        else:
            owners = sorted({owner for owner, _ in catdb_store.postgres_namespaces(source.catdb_dsn)})
            count = catdb_mysql.copy_into({o: catdb_store.PostgresSession(o, source.catdb_dsn) for o in owners},
                                          backend.catdb_dsn)
            note = f"copied {count} instances of {len(owners)} accounts from {source.name} PostgreSQL"
            LOG.warning("Categorical databases %s (PostgreSQL is left as it is)", note)
    with mem:
        mem.execute("INSERT INTO app_secrets (name, value) VALUES (?, ?) "
                    "ON CONFLICT (name) DO UPDATE SET value = excluded.value",
                    (CATDB_MARK, f"{datetime.now(timezone.utc).isoformat()} {note}"))


def flush_now():
    """Flush everything pending (used at shutdown and by tests)."""
    with _flush_lock, closing(_memory()) as mem, closing(dbbackend.connect(_state["backend"].app_dsn)) as conn:
        total = 0
        while True:
            n = flush_once(conn, mem)
            total += n
            if not n:
                break
        _state["last_flush"] = time.time()
        return total


def _run(interval):
    d = appdb.current()
    conn = None
    graph_due = 0.0
    while not _state["stop"].is_set():
        try:
            if conn is None or d.is_closed(conn):
                conn = dbbackend.connect(_state["backend"].app_dsn)
            with _flush_lock, closing(_memory()) as mem:
                n = flush_once(conn, mem)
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
        except (d.Error, sqlite3.Error, OSError) as error:
            _state["last_error"] = str(error).strip().splitlines()[0] if str(error).strip() else repr(error)
            LOG.warning("%s write-behind will retry: %s", d.label, _state["last_error"])
            if conn is not None:
                try:
                    conn.close()
                except (d.Error, OSError):
                    pass
            conn = None
            _state["stop"].wait(5)
            continue
        _state["stop"].wait(interval)
    if conn is not None:
        conn.close()


def shutdown(timeout=10):
    _state["stop"].set()
    thread = _state["thread"]
    if thread is not None:
        thread.join(timeout)
    try:
        flush_now()
    except (appdb.current().Error, sqlite3.Error, OSError) as error:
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
        "database": appdb.current().label if enabled() else None,
        "backend": backend.name if backend else None,
        "backendLabel": backend.label if backend else None,
        "memory": str(store.database_path()),
        "loadedFrom": _state["source"],
        "pendingChanges": pending,
        "lastFlushAgo": round(time.time() - _state["last_flush"], 1) if _state["last_flush"] else None,
        "lastError": _state["last_error"],
    }
