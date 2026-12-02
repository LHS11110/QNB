"""Which relational backend QNB persists to: exactly one, either the cloud (RDS) or local PostgreSQL.

Every relational store — the app database mirrored from memory (see memdb) and the categorical
databases (catdb_store) — lives on the same side. At startup the cloud is used whenever it is
configured and reachable; otherwise the local PostgreSQL containers are used.

So that the two never silently diverge, each side's app database carries a marker
``qnb_store.backend_meta``: an ``epoch`` that grows whenever that side becomes the active one, and
``superseded`` once the other side took over with newer data.

* cloud reachable, local holds newer data (higher epoch, not superseded) → copy local → cloud first
  (pg_dump / pg_restore of the app schema and the whole categorical database), then use the cloud;
* cloud reachable otherwise → use the cloud and mark local superseded;
* cloud configured but unreachable while local is superseded → the newest data is in the cloud, so
  wait for it instead of serving stale local data (``QNB_DB_ALLOW_STALE=1`` starts on local anyway;
  those writes then win and are copied to the cloud when it returns);
* cloud reachable but holding unmanaged data while local is newer → refuse to guess; the operator
  sets ``QNB_DB_RESOLVE=local`` (copy local → cloud) or ``QNB_DB_RESOLVE=cloud`` (keep the cloud).
"""

import logging
import os
import subprocess
import time
from dataclasses import dataclass

import psycopg
from psycopg import sql

LOG = logging.getLogger(__name__)
SCHEMA = "qnb_store"
META_DDL = f"""
CREATE SCHEMA IF NOT EXISTS {SCHEMA};
CREATE TABLE IF NOT EXISTS {SCHEMA}.backend_meta (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    epoch BIGINT NOT NULL,
    superseded BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""
LOCAL_POSTGRES = "host=/var/run/postgresql dbname=qnb user=qnb"
LOCAL_CATDB = "host=/var/run/catdb dbname=qnb_catalog user=qnb_catalog"


@dataclass(frozen=True)
class Backend:
    name: str  # "cloud" | "local"
    postgres_dsn: str
    catdb_dsn: str

    @property
    def label(self):
        return "클라우드(RDS)" if self.name == "cloud" else "로컬 PostgreSQL"


@dataclass(frozen=True)
class Meta:
    epoch: int
    superseded: bool


_active = None


def cloud_backend():
    pg, cat = (os.environ.get(k, "").strip() for k in ("QNB_CLOUD_POSTGRES_DSN", "QNB_CLOUD_CATDB_DSN"))
    if bool(pg) != bool(cat):
        raise RuntimeError("QNB_CLOUD_POSTGRES_DSN과 QNB_CLOUD_CATDB_DSN은 함께 설정해야 합니다 (관계형 DB는 한쪽에만 둡니다).")
    return Backend("cloud", pg, cat) if pg else None


def local_backend():
    return Backend("local",
                   os.environ.get("QNB_LOCAL_POSTGRES_DSN", "").strip() or LOCAL_POSTGRES,
                   os.environ.get("QNB_LOCAL_CATDB_DSN", "").strip() or LOCAL_CATDB)


def connect(dsn, timeout=5):
    # autocommit: every `with conn.transaction()` block is a real transaction (never a savepoint inside an
    # implicit one that a later close() would roll back)
    return psycopg.connect(dsn, connect_timeout=timeout, autocommit=True, options="-c statement_timeout=60000")


def probe(backend):
    """An open connection to the backend's app database (meta table ensured), or None."""
    if backend is None:
        return None
    try:
        conn = connect(backend.postgres_dsn, timeout=4)
        with conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(48105002)")
            for statement in META_DDL.split(";"):
                if statement.strip():
                    conn.execute(statement)
        return conn
    except psycopg.Error as error:
        LOG.warning("%s unreachable: %s", backend.name, str(error).strip().splitlines()[0] if str(error) else error)
        return None


def read_meta(conn):
    row = conn.execute(f"SELECT epoch, superseded FROM {SCHEMA}.backend_meta WHERE id = 1").fetchone()
    return Meta(int(row[0]), bool(row[1])) if row else None


def write_meta(conn, epoch, superseded):
    with conn.transaction():
        conn.execute(f"""
            INSERT INTO {SCHEMA}.backend_meta (id, epoch, superseded, updated_at) VALUES (1, %s, %s, now())
            ON CONFLICT (id) DO UPDATE SET epoch = excluded.epoch, superseded = excluded.superseded, updated_at = now()
        """, (epoch, superseded))


def has_mirror(conn):
    """Whether this side holds a copy of the app database (not just an empty schema)."""
    if not conn.execute("SELECT to_regclass(%s)", (f"{SCHEMA}._sqlite_schema",)).fetchone()[0]:
        return False
    return bool(conn.execute(f"SELECT count(*) FROM {SCHEMA}._sqlite_schema").fetchone()[0])


def holds_data(backend, conn):
    """Whether a backend already stores QNB data (app tables or categorical schemas)."""
    tables = conn.execute(
        "SELECT count(*) FROM information_schema.tables WHERE table_schema = %s AND table_name <> 'backend_meta'",
        (SCHEMA,)).fetchone()[0]
    if tables:
        return True
    try:
        with connect(backend.catdb_dsn, timeout=4) as cat:
            schemas = cat.execute(
                "SELECT count(*) FROM pg_namespace WHERE nspname LIKE 'qnb\\_%' ESCAPE '\\'").fetchone()[0]
        return bool(schemas)
    except psycopg.Error:
        return False


def _pipe(dump_args, restore_args):
    dump = subprocess.Popen(["pg_dump", "-Fc", "--no-owner", "--no-acl", *dump_args], stdout=subprocess.PIPE)
    restore = subprocess.run(["pg_restore", "--clean", "--if-exists", "--no-owner", "--no-acl", "--exit-on-error", *restore_args],
                             stdin=dump.stdout, capture_output=True, text=True)
    dump.stdout.close()
    if dump.wait() or restore.returncode:
        raise RuntimeError(f"데이터 복사 실패: {restore.stderr.strip()[-500:]}")


def copy_backend(source, target):
    """Replace the target's app schema and categorical databases with the source's."""
    LOG.warning("Copying %s → %s (newer data lives on %s)", source.name, target.name, source.name)
    with connect(target.catdb_dsn) as cat:  # categorical schemas the source no longer has would linger
        with cat.transaction():
            for (name,) in cat.execute("SELECT nspname FROM pg_namespace WHERE nspname LIKE 'qnb\\_%' ESCAPE '\\'").fetchall():
                cat.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(name)))
    _pipe(["-n", SCHEMA, "-d", source.postgres_dsn], ["-d", target.postgres_dsn])
    _pipe(["-d", source.catdb_dsn], ["-d", target.catdb_dsn])


def select(wait=True, retry_seconds=5):
    """Pick the backend for this run (see module docstring); copies data when local is newer."""
    global _active
    allow_stale = os.environ.get("QNB_DB_ALLOW_STALE") == "1"
    resolve = os.environ.get("QNB_DB_RESOLVE", "").strip()
    cloud, local = cloud_backend(), local_backend()
    while True:
        cloud_conn = probe(cloud)
        local_conn = probe(local)
        try:
            lm = read_meta(local_conn) if local_conn else None
            local_has_data = bool(local_conn) and has_mirror(local_conn)
            if cloud_conn:
                cm = read_meta(cloud_conn)
                cloud_epoch = cm.epoch if cm else 0
                # an empty local is never "newer": copying it would wipe the cloud
                local_newer = local_has_data and lm is not None and not lm.superseded and lm.epoch > cloud_epoch
                if local_newer and cm is None and holds_data(cloud, cloud_conn) and resolve not in ("local", "cloud"):
                    LOG.error("Both sides hold QNB data and their order is unknown: the cloud has unmanaged data while "
                              "local is at epoch %s. Set QNB_DB_RESOLVE=local (copy local → cloud) or "
                              "QNB_DB_RESOLVE=cloud (keep the cloud). Waiting.", lm.epoch)
                elif local_newer and resolve != "cloud":
                    copy_backend(local, cloud)
                    epoch = lm.epoch + 1
                    write_meta(cloud_conn, epoch, False)
                    write_meta(local_conn, epoch, True)
                    _active = cloud
                    return cloud
                else:
                    epoch = cloud_epoch if cm else max(cloud_epoch, lm.epoch if lm else 0) + 1
                    write_meta(cloud_conn, epoch, False)
                    if local_conn:
                        write_meta(local_conn, epoch, True)  # remember the cloud's epoch for a later fallback
                    _active = cloud
                    return cloud
            elif local_conn and cloud is not None and lm is not None and lm.superseded and allow_stale and not local_has_data:
                LOG.error("QNB_DB_ALLOW_STALE=1 ignored: local PostgreSQL holds no copy of the app data, so starting "
                          "there would serve an empty service and later overwrite the cloud. Waiting for the cloud.")
            elif local_conn and (cloud is None or lm is None or not lm.superseded or allow_stale):
                if cloud is not None and lm is not None and lm.superseded:
                    LOG.warning("QNB_DB_ALLOW_STALE=1: starting on local data older than the cloud's")
                epoch = (lm.epoch if lm else 0) + (1 if lm is None or lm.superseded else 0)
                write_meta(local_conn, epoch, False)
                _active = local
                return local
            elif cloud is not None and local_conn:
                LOG.error("The newest data is on the cloud (RDS), which is unreachable. Waiting for it rather than "
                          "serving stale local data (QNB_DB_ALLOW_STALE=1 starts on local anyway).")
            else:
                LOG.error("No relational backend is reachable (cloud: %s, local: unreachable). Waiting.",
                          "unreachable" if cloud else "not configured")
        finally:
            for conn in (cloud_conn, local_conn):
                if conn is not None:
                    conn.close()
        if not wait:
            raise RuntimeError("사용할 수 있는 관계형 데이터베이스가 없습니다.")
        time.sleep(retry_seconds)


def use(name):
    """Re-adopt the backend chosen earlier in this container (a restarted worker keeps it)."""
    global _active
    _active = cloud_backend() if name == "cloud" else local_backend()
    return _active


def active():
    return _active
