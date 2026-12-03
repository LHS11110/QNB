"""SQL dialects of the app database: where the in-memory SQLite store is written behind (see memdb).

``QNB_PERSISTENCE`` picks one: ``postgres`` (schema ``qnb_store``) or ``mysql`` (the tables live in
the database named by the connection URL, e.g. ``qnb``). Both hold the same mirror: one table per
SQLite table keyed by ``_rowid``, ``_sqlite_schema`` with the SQLite DDL, and ``backend_meta``
(see dbbackend). The categorical databases stay on PostgreSQL either way (catdb_store).

MySQL connection URL (``QNB_CLOUD_MYSQL_URL``, ``QNB_LOCAL_MYSQL_URL``)::

    mysql://qnb:<url-encoded password>@<endpoint>:3306/qnb?ssl_ca=/etc/ssl/rds/global-bundle.pem
    mysql://qnb:<password>@localhost/qnb?unix_socket=/var/run/mysqld/mysqld.sock

With ``ssl_ca`` the server certificate and host name are verified (like ``sslmode=verify-full``).
"""

import os
from contextlib import contextmanager
from urllib.parse import parse_qs, unquote, urlsplit

SCHEMA = "qnb_store"  # PostgreSQL schema of the mirror
LOCK_META, LOCK_MIRROR = 48105002, 48105003


def persistence():
    """``postgres`` or ``mysql`` when the write-behind store is on, else ``""``."""
    value = os.environ.get("QNB_PERSISTENCE", "").strip().lower()
    return value if value in ("postgres", "mysql") else ""


def current():
    return MYSQL if persistence() == "mysql" else POSTGRES


class PostgresDialect:
    name = "postgres"
    label = "PostgreSQL"
    ROWID = "_rowid"

    def __init__(self):
        import psycopg
        self._psycopg = psycopg
        self.Error = psycopg.Error

    # connections
    def connect(self, dsn, timeout=5):
        # autocommit: every transaction() block is a real transaction (never a savepoint inside an
        # implicit one that a later close() would roll back)
        return self._psycopg.connect(dsn, connect_timeout=timeout, autocommit=True,
                                     options="-c statement_timeout=60000")

    @contextmanager
    def transaction(self, conn, lock=None):
        with conn.transaction():
            if lock is not None:
                conn.execute("SELECT pg_advisory_xact_lock(%s)", (lock,))
            yield conn

    def execute(self, conn, statement, params=None):
        return conn.execute(statement, params)

    def executemany(self, conn, statement, rows):
        with conn.cursor() as cursor:
            cursor.executemany(statement, rows)

    def is_closed(self, conn):
        return conn.closed

    # names and types
    @staticmethod
    def q(name):
        return '"' + name.replace('"', '""') + '"'

    def table(self, name):
        return f"{self.q(SCHEMA)}.{self.q(name)}"

    @staticmethod
    def column_type(declared):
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

    # catalog
    def create_namespace(self, conn):
        conn.execute(f"CREATE SCHEMA IF NOT EXISTS {self.q(SCHEMA)}")

    def table_exists(self, conn, name):
        return bool(conn.execute("SELECT to_regclass(%s)", (f"{SCHEMA}.{name}",)).fetchone()[0])

    def columns(self, conn, name):
        return {r[0] for r in conn.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = %s AND table_name = %s",
            (SCHEMA, name))}

    def tables(self, conn):
        return [r[0] for r in conn.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = %s", (SCHEMA,))]

    def create_meta(self, conn):
        conn.execute(f"""CREATE TABLE IF NOT EXISTS {self.table('backend_meta')} (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            epoch BIGINT NOT NULL,
            superseded BOOLEAN NOT NULL DEFAULT FALSE,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now())""")

    def write_meta(self, conn, epoch, superseded):
        conn.execute(f"""
            INSERT INTO {self.table('backend_meta')} (id, epoch, superseded, updated_at) VALUES (1, %s, %s, now())
            ON CONFLICT (id) DO UPDATE SET epoch = excluded.epoch, superseded = excluded.superseded, updated_at = now()
        """, (epoch, superseded))

    def create_schema_table(self, conn):
        conn.execute(f"""CREATE TABLE IF NOT EXISTS {self.table('_sqlite_schema')} (
            name TEXT PRIMARY KEY, type TEXT NOT NULL, tbl TEXT NOT NULL, ord INTEGER NOT NULL, sql TEXT NOT NULL)""")

    def create_table(self, conn, name):
        conn.execute(f"CREATE TABLE IF NOT EXISTS {self.table(name)} ({self.ROWID} BIGINT PRIMARY KEY)")

    def add_column(self, conn, name, column, declared):
        conn.execute(f"ALTER TABLE {self.table(name)} ADD COLUMN {self.q(column)} {self.column_type(declared)}")

    # rows
    def upsert_sql(self, name, cols):
        all_cols = [self.ROWID, *cols]
        return (f"INSERT INTO {self.table(name)} ({', '.join(map(self.q, all_cols))}) "
                f"VALUES ({', '.join('%s' for _ in all_cols)}) ON CONFLICT ({self.ROWID}) DO UPDATE SET "
                + ", ".join(f"{self.q(c)} = excluded.{self.q(c)}" for c in cols))

    def delete_rows(self, conn, name, rowids):
        conn.execute(f"DELETE FROM {self.table(name)} WHERE {self.ROWID} = ANY(%s)", (list(rowids),))

    def stream(self, conn, statement, size=1000):
        """Rows of a large SELECT in chunks, without loading the whole table (server-side cursor)."""
        with conn.transaction(), conn.cursor(name="qnb_stream") as cursor:
            cursor.execute(statement)
            while True:
                chunk = cursor.fetchmany(size)
                if not chunk:
                    return
                yield chunk

    def drop_mirror(self, conn):
        conn.execute(f"DROP SCHEMA IF EXISTS {self.q(SCHEMA)} CASCADE")


def parse_mysql_url(url, default_database="qnb"):
    """Connection arguments for PyMySQL from ``mysql://user:pass@host:port/db?ssl_ca=…&unix_socket=…``.

    Without a database in the URL, ``default_database`` is used (None: connect to none, as the
    categorical store does — it addresses its per-account databases by name)."""
    parts = urlsplit(url)
    if parts.scheme not in ("mysql", "mysql+pymysql"):
        raise ValueError("MySQL 연결 URL은 mysql://로 시작해야 합니다.")
    query = {k: v[-1] for k, v in parse_qs(parts.query).items()}
    args = {
        "host": parts.hostname or "localhost",
        "port": parts.port or 3306,
        "user": unquote(parts.username or ""),
        "password": unquote(parts.password or ""),
        "database": unquote(parts.path.lstrip("/")) or default_database,
        "charset": "utf8mb4",
    }
    if query.get("unix_socket"):
        args["unix_socket"] = query["unix_socket"]
    if query.get("ssl_ca"):
        # verify the certificate chain and the host name, like libpq's sslmode=verify-full
        # keyword form: PyMySQL 1.2 ignores the CA of an ssl={"ca": …} dict combined with ssl_verify_*
        args["ssl_ca"] = query["ssl_ca"]
        args["ssl_verify_cert"] = True
        args["ssl_verify_identity"] = query.get("ssl_verify_identity", "true") != "false"
    return args


class MySQLDialect(PostgresDialect):
    name = "mysql"
    label = "MySQL"
    TABLE_OPTIONS = "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin"

    def __init__(self):  # noqa: D401 - no psycopg needed
        import pymysql
        self._pymysql = pymysql
        self.Error = pymysql.Error

    def connect(self, dsn, timeout=5, default_database="qnb"):
        conn = self._pymysql.connect(**parse_mysql_url(dsn, default_database), connect_timeout=timeout, read_timeout=60,
                                     write_timeout=60, autocommit=True)
        with conn.cursor() as cursor:  # strict: never silently truncate or coerce a value
            cursor.execute("SET SESSION sql_mode = 'STRICT_ALL_TABLES,NO_ZERO_DATE,ONLY_FULL_GROUP_BY'")
        return conn

    @contextmanager
    def transaction(self, conn, lock=None):
        # GET_LOCK is held by the session, not the transaction: release it explicitly
        if lock is not None:
            got = self.execute(conn, "SELECT GET_LOCK(%s, 60)", (f"qnb_{lock}",)).fetchone()[0]
            if got != 1:
                raise self._pymysql.OperationalError(f"lock qnb_{lock} not acquired")
        try:
            conn.begin()
            try:
                yield conn
            except BaseException:
                conn.rollback()
                raise
            conn.commit()
        finally:
            if lock is not None:
                self.execute(conn, "SELECT RELEASE_LOCK(%s)", (f"qnb_{lock}",))

    def execute(self, conn, statement, params=None):
        cursor = conn.cursor()
        cursor.execute(statement, params)
        return cursor

    def executemany(self, conn, statement, rows):
        with conn.cursor() as cursor:
            cursor.executemany(statement, rows)

    def is_closed(self, conn):
        return not conn.open

    @staticmethod
    def q(name):
        return "`" + name.replace("`", "``") + "`"

    def table(self, name):
        return self.q(name)  # the database of the connection URL is the namespace

    @staticmethod
    def column_type(declared):
        """MySQL column type for a SQLite declared type (SQLite affinity rules)."""
        t = (declared or "").upper()
        if "INT" in t:
            return "BIGINT"
        if any(k in t for k in ("CHAR", "CLOB", "TEXT")):
            return "LONGTEXT"
        if "BLOB" in t or not t:
            return "LONGBLOB"
        if any(k in t for k in ("REAL", "FLOA", "DOUB")):
            return "DOUBLE"
        return "DECIMAL(65,30)"

    def create_namespace(self, conn):
        pass  # the database exists already (deploy/rds/init-mysql.sql or the local container)

    def table_exists(self, conn, name):
        return bool(self.execute(conn, "SELECT count(*) FROM information_schema.tables "
                                       "WHERE table_schema = DATABASE() AND table_name = %s", (name,)).fetchone()[0])

    def columns(self, conn, name):
        return {r[0] for r in self.execute(conn, "SELECT column_name FROM information_schema.columns "
                                                 "WHERE table_schema = DATABASE() AND table_name = %s", (name,))}

    def tables(self, conn):
        return [r[0] for r in self.execute(
            conn, "SELECT table_name FROM information_schema.tables WHERE table_schema = DATABASE()")]

    def create_meta(self, conn):
        self.execute(conn, f"""CREATE TABLE IF NOT EXISTS {self.table('backend_meta')} (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            epoch BIGINT NOT NULL,
            superseded BOOLEAN NOT NULL DEFAULT FALSE,
            updated_at TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)) {self.TABLE_OPTIONS}""")

    def write_meta(self, conn, epoch, superseded):
        self.execute(conn, f"""
            INSERT INTO {self.table('backend_meta')} (id, epoch, superseded, updated_at)
            VALUES (1, %s, %s, CURRENT_TIMESTAMP(6)) AS new
            ON DUPLICATE KEY UPDATE epoch = new.epoch, superseded = new.superseded, updated_at = new.updated_at
        """, (epoch, superseded))

    def create_schema_table(self, conn):
        self.execute(conn, f"""CREATE TABLE IF NOT EXISTS {self.table('_sqlite_schema')} (
            name VARCHAR(255) PRIMARY KEY, type VARCHAR(16) NOT NULL, tbl VARCHAR(255) NOT NULL,
            ord INTEGER NOT NULL, `sql` LONGTEXT NOT NULL) {self.TABLE_OPTIONS}""")

    def create_table(self, conn, name):
        self.execute(conn, f"CREATE TABLE IF NOT EXISTS {self.table(name)} ({self.ROWID} BIGINT PRIMARY KEY) "
                           + self.TABLE_OPTIONS)

    def add_column(self, conn, name, column, declared):
        self.execute(conn, f"ALTER TABLE {self.table(name)} ADD COLUMN {self.q(column)} {self.column_type(declared)}")

    def upsert_sql(self, name, cols):
        all_cols = [self.ROWID, *cols]
        # the row alias form (MySQL 8.0.19+) replaces the deprecated VALUES() function
        return (f"INSERT INTO {self.table(name)} ({', '.join(map(self.q, all_cols))}) "
                f"VALUES ({', '.join('%s' for _ in all_cols)}) AS new ON DUPLICATE KEY UPDATE "
                + ", ".join(f"{self.q(c)} = new.{self.q(c)}" for c in cols))

    def delete_rows(self, conn, name, rowids):
        rowids = list(rowids)
        self.execute(conn, f"DELETE FROM {self.table(name)} WHERE {self.ROWID} IN "
                           f"({', '.join('%s' for _ in rowids)})", rowids)

    def stream(self, conn, statement, size=1000):
        """Rows of a large SELECT in chunks (unbuffered cursor: the table is never held whole)."""
        with conn.cursor(self._pymysql.cursors.SSCursor) as cursor:
            cursor.execute(statement)
            while True:
                chunk = cursor.fetchmany(size)
                if not chunk:
                    return
                yield chunk

    def drop_mirror(self, conn):
        for name in self.tables(conn):
            self.execute(conn, f"DROP TABLE IF EXISTS {self.table(name)}")


class _Lazy:
    """Import the driver only when the dialect is used (tests run without one or the other)."""

    def __init__(self, cls):
        self._cls = cls
        self._obj = None

    def __getattr__(self, attr):
        if self._obj is None:
            self._obj = self._cls()
        return getattr(self._obj, attr)


POSTGRES = _Lazy(PostgresDialect)
MYSQL = _Lazy(MySQLDialect)
