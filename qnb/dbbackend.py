"""Which relational backend QNB persists to: exactly one side, either the cloud (RDS) or local.

Every relational store — the app database mirrored from memory (see memdb) and the categorical
databases (catdb_store / catdb_mysql) — lives on the same side, on PostgreSQL or, with
``QNB_PERSISTENCE=mysql``, on MySQL (see appdb).
At startup the cloud is used whenever it is configured and reachable; otherwise the local
containers are used.

So that the two never silently diverge, each side's app database carries a marker
``backend_meta``: an ``epoch`` that grows whenever that side becomes the active one, and
``superseded`` once the other side took over with newer data.

* cloud reachable, local holds newer data (higher epoch, not superseded) → copy local → cloud first
  (the app mirror and the whole categorical database), then use the cloud;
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

from . import appdb

LOG = logging.getLogger(__name__)
SCHEMA = appdb.SCHEMA
LOCAL_POSTGRES = "host=/var/run/postgresql dbname=qnb user=qnb"
LOCAL_CATDB = "host=/var/run/catdb dbname=qnb_catalog user=qnb_catalog"
LOCAL_MYSQL = "mysql://qnb@localhost/qnb?unix_socket=/var/run/mysqld/mysqld.sock"
LOCAL_MYSQL_CATDB = "mysql://qnb_catalog@localhost/?unix_socket=/var/run/mysqld/mysqld.sock"


@dataclass(frozen=True)
class Backend:
    name: str  # "cloud" | "local"
    app_dsn: str  # the app database: PostgreSQL DSN or MySQL URL (appdb.current())
    catdb_dsn: str  # the categorical store, of the same kind

    @property
    def label(self):
        return "클라우드(RDS)" if self.name == "cloud" else f"로컬 {appdb.current().label}"


@dataclass(frozen=True)
class Meta:
    epoch: int
    superseded: bool


_active = None


def _app_dsn(side, dialect):
    """The app database of one side for the given dialect, from the environment."""
    if dialect.name == "mysql":
        return os.environ.get(f"QNB_{side.upper()}_MYSQL_URL", "").strip() or ("" if side == "cloud" else LOCAL_MYSQL)
    return os.environ.get(f"QNB_{side.upper()}_POSTGRES_DSN", "").strip() or ("" if side == "cloud" else LOCAL_POSTGRES)


def _catdb_dsn(side, dialect):
    """The categorical store of one side: QNB_<SIDE>_CATDB_URL (MySQL) or QNB_<SIDE>_CATDB_DSN."""
    if dialect.name == "mysql":
        return os.environ.get(f"QNB_{side.upper()}_CATDB_URL", "").strip() or ("" if side == "cloud" else LOCAL_MYSQL_CATDB)
    return os.environ.get(f"QNB_{side.upper()}_CATDB_DSN", "").strip() or ("" if side == "cloud" else LOCAL_CATDB)


def cloud_backend(dialect=None):
    dialect = dialect or appdb.current()
    app, cat = _app_dsn("cloud", dialect), _catdb_dsn("cloud", dialect)
    if bool(app) != bool(cat):
        names = ("QNB_CLOUD_MYSQL_URL", "QNB_CLOUD_CATDB_URL") if dialect.name == "mysql" else \
            ("QNB_CLOUD_POSTGRES_DSN", "QNB_CLOUD_CATDB_DSN")
        raise RuntimeError(f"{names[0]}과 {names[1]}은 함께 설정해야 합니다 (관계형 DB는 한쪽에만 둡니다).")
    return Backend("cloud", app, cat) if app else None


def local_backend(dialect=None):
    dialect = dialect or appdb.current()
    return Backend("local", _app_dsn("local", dialect), _catdb_dsn("local", dialect))


def connect(dsn, timeout=5, dialect=None):
    """A connection to an app database (autocommit; use the dialect's transaction())."""
    return (dialect or appdb.current()).connect(dsn, timeout)


def probe(backend, dialect=None):
    """An open connection to the backend's app database (meta table ensured), or None."""
    if backend is None:
        return None
    d = dialect or appdb.current()
    try:
        conn = connect(backend.app_dsn, timeout=4, dialect=d)
        with d.transaction(conn, lock=appdb.LOCK_META):
            d.create_namespace(conn)
            d.create_meta(conn)
        return conn
    except (d.Error, OSError, ValueError) as error:
        LOG.warning("%s unreachable: %s", backend.name, str(error).strip().splitlines()[0] if str(error) else error)
        return None


def read_meta(conn, dialect=None):
    d = dialect or appdb.current()
    row = d.execute(conn, f"SELECT epoch, superseded FROM {d.table('backend_meta')} WHERE id = 1").fetchone()
    return Meta(int(row[0]), bool(row[1])) if row else None


def write_meta(conn, epoch, superseded, dialect=None):
    d = dialect or appdb.current()
    with d.transaction(conn):
        d.write_meta(conn, epoch, superseded)


def has_mirror(conn, dialect=None):
    """Whether this side holds a copy of the app database (not just an empty schema)."""
    d = dialect or appdb.current()
    if not d.table_exists(conn, "_sqlite_schema"):
        return False
    return bool(d.execute(conn, f"SELECT count(*) FROM {d.table('_sqlite_schema')}").fetchone()[0])


def holds_data(backend, conn, dialect=None):
    """Whether a backend already stores QNB data (app tables or categorical schemas)."""
    d = dialect or appdb.current()
    if [t for t in d.tables(conn) if t != "backend_meta"]:
        return True
    if d.name == "mysql":
        from . import catdb_mysql, catdb_store  # noqa: PLC0415
        try:
            return bool(catdb_mysql.namespaces(backend.catdb_dsn))
        except catdb_store.StoreError:
            return False
    try:
        with appdb.POSTGRES.connect(backend.catdb_dsn, timeout=4) as cat:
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
    """Replace the target's app mirror and categorical databases with the source's."""
    LOG.warning("Copying %s → %s (newer data lives on %s)", source.name, target.name, source.name)
    if appdb.current().name == "mysql":
        from . import catdb_mysql, memdb  # noqa: PLC0415 - both import this module
        memdb.copy_mirror(source.app_dsn, target.app_dsn)
        catdb_mysql.drop_all(target.catdb_dsn)
        owners = {owner for owner, _ in catdb_mysql.namespaces(source.catdb_dsn)}
        catdb_mysql.copy_into({o: catdb_mysql.Session(o, source.catdb_dsn) for o in owners}, target.catdb_dsn)
        return
    with appdb.POSTGRES.connect(target.catdb_dsn) as cat:  # categorical schemas the source no longer has would linger
        with cat.transaction():
            for (name,) in cat.execute("SELECT nspname FROM pg_namespace WHERE nspname LIKE 'qnb\\_%' ESCAPE '\\'").fetchall():
                cat.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(name)))
    _pipe(["-n", SCHEMA, "-d", source.app_dsn], ["-d", target.app_dsn])
    _pipe(["-d", source.catdb_dsn], ["-d", target.catdb_dsn])


def postgres_migration_source(backend, wait=True, retry_seconds=5):
    """For a first start on MySQL: the PostgreSQL side holding the app data from before the switch.

    The same rules as select() decide which PostgreSQL side is newest, without changing either:
    the cloud when reachable, local only when it was not superseded by the cloud. None when neither
    holds data (a new installation). Waits while the newest copy (the cloud) is unreachable."""
    pg = appdb.POSTGRES
    cloud = cloud_backend(pg) if os.environ.get("QNB_CLOUD_POSTGRES_DSN", "").strip() else None
    local = local_backend(pg)
    while True:
        found = {}
        for side in (cloud, local):
            if side is None:
                continue
            try:
                with connect(side.app_dsn, timeout=4, dialect=pg) as conn:
                    meta = read_meta(conn, pg) if pg.table_exists(conn, "backend_meta") else None
                    found[side.name] = (side, has_mirror(conn, pg), meta)
            except pg.Error as error:
                LOG.warning("PostgreSQL %s unreachable for the MySQL migration: %s", side.name,
                            str(error).strip().splitlines()[0] if str(error) else error)
        if "cloud" in found:
            side, data, _ = found["cloud"]
            if data:
                return side
        local_found = found.get("local")
        local_ok = local_found and local_found[1] and not (local_found[2] and local_found[2].superseded)
        if local_ok and (cloud is None or "cloud" in found):
            return local_found[0]
        if cloud is not None and "cloud" not in found and local_found and local_found[1]:
            LOG.error("MySQL is empty and the newest PostgreSQL data is on the cloud, which is unreachable: "
                      "waiting for it before copying the data over.")
        elif cloud is None or "cloud" in found:
            return None  # nothing to migrate: a new installation
        if not wait:
            raise RuntimeError("PostgreSQL 데이터를 MySQL로 옮길 수 없습니다(클라우드에 연결할 수 없음).")
        time.sleep(retry_seconds)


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
                LOG.error("QNB_DB_ALLOW_STALE=1 ignored: the local app database holds no copy of the app data, so starting "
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
