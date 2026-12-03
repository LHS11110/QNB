"""Which MySQL backend QNB persists to: exactly one side, either the cloud (RDS) or local.

Every relational store — the app database mirrored from memory (see memdb) and the categorical
databases (catdb_mysql) — lives on the same side. At startup the cloud is used whenever it is
configured and reachable; otherwise the local ``mysql`` container is used.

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
import time
from dataclasses import dataclass

from . import appdb

LOG = logging.getLogger(__name__)
LOCAL_MYSQL = "mysql://qnb@localhost/qnb?unix_socket=/var/run/mysqld/mysqld.sock"
LOCAL_MYSQL_CATDB = "mysql://qnb_catalog@localhost/?unix_socket=/var/run/mysqld/mysqld.sock"


@dataclass(frozen=True)
class Backend:
    name: str  # "cloud" | "local"
    app_dsn: str  # MySQL URL of the app database
    catdb_dsn: str  # MySQL URL of the categorical store (no database: it addresses qnb_<n>_<db> by name)

    @property
    def label(self):
        return "클라우드(RDS)" if self.name == "cloud" else "로컬 MySQL"


@dataclass(frozen=True)
class Meta:
    epoch: int
    superseded: bool


_active = None


def _env(name, local_default, side):
    return os.environ.get(f"QNB_{side.upper()}_{name}", "").strip() or ("" if side == "cloud" else local_default)


def cloud_backend():
    app, cat = _env("MYSQL_URL", LOCAL_MYSQL, "cloud"), _env("CATDB_URL", LOCAL_MYSQL_CATDB, "cloud")
    if bool(app) != bool(cat):
        raise RuntimeError("QNB_CLOUD_MYSQL_URL과 QNB_CLOUD_CATDB_URL은 함께 설정해야 합니다 (관계형 DB는 한쪽에만 둡니다).")
    return Backend("cloud", app, cat) if app else None


def local_backend():
    return Backend("local", _env("MYSQL_URL", LOCAL_MYSQL, "local"), _env("CATDB_URL", LOCAL_MYSQL_CATDB, "local"))


def connect(dsn, timeout=5):
    """A connection to an app database (autocommit; use appdb.MYSQL.transaction())."""
    return appdb.MYSQL.connect(dsn, timeout)


def probe(backend):
    """An open connection to the backend's app database (meta table ensured), or None."""
    if backend is None:
        return None
    d = appdb.MYSQL
    try:
        conn = connect(backend.app_dsn, timeout=4)
        with d.transaction(conn, lock=appdb.LOCK_META):
            d.create_meta(conn)
        return conn
    except (d.Error, OSError, ValueError) as error:
        LOG.warning("%s unreachable: %s", backend.name, str(error).strip().splitlines()[0] if str(error) else error)
        return None


def read_meta(conn):
    d = appdb.MYSQL
    row = d.execute(conn, f"SELECT epoch, superseded FROM {d.table('backend_meta')} WHERE id = 1").fetchone()
    return Meta(int(row[0]), bool(row[1])) if row else None


def write_meta(conn, epoch, superseded):
    d = appdb.MYSQL
    with d.transaction(conn):
        d.write_meta(conn, epoch, superseded)


def has_mirror(conn):
    """Whether this side holds a copy of the app database (not just an empty schema)."""
    d = appdb.MYSQL
    if not d.table_exists(conn, "_sqlite_schema"):
        return False
    return bool(d.execute(conn, f"SELECT count(*) FROM {d.table('_sqlite_schema')}").fetchone()[0])


def holds_data(backend, conn):
    """Whether a backend already stores QNB data (app tables or categorical databases)."""
    if [t for t in appdb.MYSQL.tables(conn) if t != "backend_meta"]:
        return True
    from . import catdb_mysql, catdb_store  # noqa: PLC0415
    try:
        return bool(catdb_mysql.namespaces(backend.catdb_dsn))
    except catdb_store.StoreError:
        return False


def copy_backend(source, target):
    """Replace the target's app mirror and categorical databases with the source's."""
    LOG.warning("Copying %s → %s (newer data lives on %s)", source.name, target.name, source.name)
    from . import catdb_mysql, memdb  # noqa: PLC0415 - both import this module
    memdb.copy_mirror(source.app_dsn, target.app_dsn)
    catdb_mysql.drop_all(target.catdb_dsn)
    owners = {owner for owner, _ in catdb_mysql.namespaces(source.catdb_dsn)}
    catdb_mysql.copy_into({o: catdb_mysql.Session(o, source.catdb_dsn) for o in owners}, target.catdb_dsn)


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
