import importlib.util
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

if importlib.util.find_spec("psycopg") is None:
    raise unittest.SkipTest("psycopg is required for the in-memory store")

from qnb import appdb, dbbackend, memdb

PG = os.environ.get("QNB_TEST_POSTGRES_DSN", "").strip()
MY = os.environ.get("QNB_TEST_MYSQL_URL", "").strip()
MY_CATDB = os.environ.get("QNB_TEST_CATDB_URL", "").strip()  # a MySQL user that may create qnb_* databases


def memory(path):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    return db


class CaptureTests(unittest.TestCase):
    def test_type_mapping_follows_sqlite_affinity(self):
        self.assertEqual(memdb._pg_type("INTEGER"), "BIGINT")
        self.assertEqual(memdb._pg_type("VARCHAR(20)"), "TEXT")
        self.assertEqual(memdb._pg_type("REAL"), "DOUBLE PRECISION")
        self.assertEqual(memdb._pg_type(""), "BYTEA")
        self.assertEqual(memdb._pg_type("BOOLEAN"), "NUMERIC")

    def test_mysql_type_mapping_and_url(self):
        self.assertEqual([appdb.MySQLDialect.column_type(t) for t in ("INTEGER", "TEXT", "REAL", "", "BOOLEAN")],
                         ["BIGINT", "LONGTEXT", "DOUBLE", "LONGBLOB", "DECIMAL(65,30)"])
        args = appdb.parse_mysql_url("mysql://qnb:p%40ss%3Aword@db.example.com:3307/app?ssl_ca=/ca.pem")
        self.assertEqual({k: args[k] for k in ("host", "port", "user", "password", "database", "charset")},
                         {"host": "db.example.com", "port": 3307, "user": "qnb", "password": "p@ss:word",
                          "database": "app", "charset": "utf8mb4"})
        self.assertEqual((args["ssl_ca"], args["ssl_verify_cert"], args["ssl_verify_identity"]), ("/ca.pem", True, True))
        local = appdb.parse_mysql_url("mysql://qnb:x@localhost/qnb?unix_socket=/run/m.sock")
        self.assertEqual((local["unix_socket"], local["port"], "ssl_ca" in local), ("/run/m.sock", 3306, False))
        self.assertIsNone(appdb.parse_mysql_url("mysql://c:x@host/", default_database=None)["database"])
        with self.assertRaises(ValueError):
            appdb.parse_mysql_url("postgres://qnb@host/qnb")

    def test_persistence_picks_the_dialect(self):
        for value, dialect in (("postgres", "postgres"), ("mysql", "mysql"), ("MySQL", "mysql"), ("", "postgres")):
            with patch.dict(os.environ, {"QNB_PERSISTENCE": value}):
                self.assertEqual(appdb.current().name, dialect)
                self.assertEqual(memdb.enabled(), bool(value))
        with patch.dict(os.environ, {"QNB_PERSISTENCE": "mysql", "QNB_CLOUD_MYSQL_URL": "mysql://a@b/qnb",
                                     "QNB_CLOUD_CATDB_URL": "mysql://c@d/"}):
            self.assertEqual(dbbackend.cloud_backend().app_dsn, "mysql://a@b/qnb")
            self.assertTrue(dbbackend.local_backend().app_dsn.startswith("mysql://"))
        with patch.dict(os.environ, {"QNB_PERSISTENCE": "mysql", "QNB_CLOUD_MYSQL_URL": "", "QNB_CLOUD_CATDB_URL": "mysql://c@d/"}):
            with self.assertRaises(RuntimeError):  # one side holds everything: both or neither
                dbbackend.cloud_backend()

    def test_capture_records_changes_and_drops_rolled_back_work(self):
        with tempfile.TemporaryDirectory() as td, closing(memory(Path(td) / "m.sqlite3")) as db:
            db.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
            memdb.install_capture(db)
            with db:
                db.execute("INSERT INTO t (v) VALUES ('a')")
                db.execute("UPDATE t SET v = 'b'")
                db.execute("DELETE FROM t")
            try:
                with db:
                    db.execute("INSERT INTO t (v) VALUES ('rolled back')")
                    raise RuntimeError
            except RuntimeError:
                pass
            rows = [tuple(r) for r in db.execute(f"SELECT tbl, rid FROM {memdb.CHANGES} ORDER BY seq")]
            self.assertEqual(rows, [("t", 1)] * 4)  # insert, update (old + new), delete; nothing from the rollback
            self.assertNotIn(memdb.CHANGES, memdb._user_tables(db))


class BackendChoiceTests(unittest.TestCase):
    """The decision rules of dbbackend.select with the I/O replaced."""

    def tearDown(self):
        dbbackend._active = None  # select() records its fake choice; later tests must not inherit it

    def choose(self, *, cloud_up=True, cloud_meta=None, local_meta=None, local_data=True, cloud_data=False, env=None):
        writes, copies = [], []
        cloud = dbbackend.Backend("cloud", "c", "cc")
        local = dbbackend.Backend("local", "l", "lc")
        class Conn:
            def close(self):
                pass
        conns = {"cloud": Conn() if cloud_up else None, "local": Conn()}
        metas = {id(conns["cloud"]): cloud_meta, id(conns["local"]): local_meta}
        with patch.dict(os.environ, env or {}, clear=False), \
                patch.object(dbbackend, "cloud_backend", return_value=cloud), \
                patch.object(dbbackend, "local_backend", return_value=local), \
                patch.object(dbbackend, "probe", side_effect=lambda b: conns[b.name]), \
                patch.object(dbbackend, "read_meta", side_effect=lambda c: metas[id(c)]), \
                patch.object(dbbackend, "has_mirror", side_effect=lambda c: local_data if c is conns["local"] else True), \
                patch.object(dbbackend, "holds_data", return_value=cloud_data), \
                patch.object(dbbackend, "copy_backend", side_effect=lambda s, t: copies.append((s.name, t.name))), \
                patch.object(dbbackend, "write_meta", side_effect=lambda c, e, s: writes.append(("cloud" if c is conns["cloud"] else "local", e, s))), \
                patch("time.sleep", side_effect=TimeoutError("would wait")):
            try:
                chosen = dbbackend.select().name
            except TimeoutError:
                chosen = "wait"
        return chosen, copies, writes

    def test_cloud_reachable_wins_and_local_is_marked_superseded(self):
        chosen, copies, writes = self.choose(cloud_meta=None, local_meta=None)
        self.assertEqual((chosen, copies), ("cloud", []))
        self.assertIn(("cloud", 1, False), writes)
        self.assertIn(("local", 1, True), writes)

    def test_newer_local_is_copied_to_the_cloud_first(self):
        chosen, copies, _ = self.choose(cloud_meta=dbbackend.Meta(2, False), local_meta=dbbackend.Meta(3, False))
        self.assertEqual((chosen, copies), ("cloud", [("local", "cloud")]))

    def test_empty_local_is_never_copied_over_the_cloud(self):
        chosen, copies, _ = self.choose(cloud_meta=dbbackend.Meta(2, False), local_meta=dbbackend.Meta(3, False), local_data=False)
        self.assertEqual((chosen, copies), ("cloud", []))

    def test_stale_local_waits_for_the_cloud(self):
        self.assertEqual(self.choose(cloud_up=False, local_meta=dbbackend.Meta(2, True))[0], "wait")

    def test_allow_stale_starts_local_only_when_it_has_data(self):
        stale = dbbackend.Meta(2, True)
        self.assertEqual(self.choose(cloud_up=False, local_meta=stale, env={"QNB_DB_ALLOW_STALE": "1"})[0], "local")
        self.assertEqual(self.choose(cloud_up=False, local_meta=stale, local_data=False, env={"QNB_DB_ALLOW_STALE": "1"})[0], "wait")

    def test_unknown_order_needs_an_operator_decision(self):
        args = dict(cloud_meta=None, local_meta=dbbackend.Meta(1, False), cloud_data=True)
        self.assertEqual(self.choose(**args)[0], "wait")
        self.assertEqual(self.choose(**args, env={"QNB_DB_RESOLVE": "local"})[1], [("local", "cloud")])
        self.assertEqual(self.choose(**args, env={"QNB_DB_RESOLVE": "cloud"})[:2], ("cloud", []))


class RoundTrip:
    """Flush, extend and hydrate the mirror on a real database (one subclass per dialect)."""
    dialect = None
    dsn = None

    def setUp(self):
        self.d = self.dialect
        self.conn = self.d.connect(self.dsn)
        self.d.drop_mirror(self.conn)
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.d.drop_mirror(self.conn)
        self.conn.close()
        self.tmp.cleanup()

    def build(self, mem):
        mem.executescript("""
            CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT NOT NULL, score REAL, data BLOB, flag BOOLEAN);
            CREATE INDEX items_name ON items (name);
            CREATE TABLE log (msg TEXT);
            CREATE TRIGGER items_log AFTER INSERT ON items BEGIN INSERT INTO log VALUES (NEW.name); END;
        """)

    def test_flush_and_hydrate_round_trip(self):
        with closing(memory(Path(self.tmp.name) / "a.sqlite3")) as mem:
            self.build(mem)
            memdb.ensure_mirror(self.conn, mem, self.d)
            memdb.install_capture(mem)
            with mem:
                mem.execute("INSERT INTO items VALUES (1, 'a', 1.5, x'00ff', 1)")
                mem.execute("INSERT INTO items VALUES (7, 'b', NULL, NULL, 0)")
                mem.execute("INSERT INTO items VALUES (9, 'gone', 2.0, NULL, 1)")
                mem.execute("UPDATE items SET name = 'a2' WHERE id = 1")
                mem.execute("DELETE FROM items WHERE id = 9")
                mem.execute("INSERT INTO log VALUES ('한글 😀 Case')")
            self.assertGreater(memdb.flush_once(self.conn, mem, dialect=self.d), 0)
            self.assertEqual(memdb.flush_once(self.conn, mem, dialect=self.d), 0)
            # a column added later is mirrored too
            mem.execute("ALTER TABLE items ADD COLUMN note TEXT")
            memdb.ensure_mirror(self.conn, mem, self.d)
            with mem:
                mem.execute("UPDATE items SET note = 'hi' WHERE id = 7")
            memdb.flush_once(self.conn, mem, dialect=self.d)
        self.assertTrue(memdb.mirror_has_data(self.conn, self.d))
        with closing(memory(Path(self.tmp.name) / "b.sqlite3")) as fresh:
            self.assertEqual(memdb.hydrate(self.conn, fresh, self.d), 2 + 4)  # items + log rows
            rows = [tuple(r) for r in fresh.execute("SELECT rowid, id, name, score, data, flag, note FROM items ORDER BY id")]
            self.assertEqual(rows, [(1, 1, "a2", 1.5, b"\x00\xff", 1, None), (7, 7, "b", None, None, 0, "hi")])
            self.assertIn(("한글 😀 Case",), [tuple(r) for r in fresh.execute("SELECT msg FROM log")])
            self.assertEqual({r[0] for r in fresh.execute("SELECT name FROM sqlite_master WHERE type IN ('index', 'trigger')")},
                             {"items_name", "items_log"})
            fresh.execute("INSERT INTO items (name) VALUES ('after')")  # restored trigger still fires
            self.assertEqual(fresh.execute("SELECT count(*) FROM log").fetchone()[0], 5)

    def test_backend_meta(self):
        with self.d.transaction(self.conn, lock=appdb.LOCK_META):
            self.d.create_namespace(self.conn)
            self.d.create_meta(self.conn)
        self.assertIsNone(dbbackend.read_meta(self.conn, self.d))
        dbbackend.write_meta(self.conn, 3, False, self.d)
        dbbackend.write_meta(self.conn, 4, True, self.d)
        self.assertEqual(dbbackend.read_meta(self.conn, self.d), dbbackend.Meta(4, True))
        self.assertFalse(dbbackend.has_mirror(self.conn, self.d))


@unittest.skipUnless(PG, "QNB_TEST_POSTGRES_DSN (a scratch PostgreSQL database) is required")
class PostgresRoundTripTests(RoundTrip, unittest.TestCase):
    dialect = appdb.POSTGRES
    dsn = PG


@unittest.skipUnless(MY and importlib.util.find_spec("pymysql"), "QNB_TEST_MYSQL_URL (a scratch MySQL database) is required")
class MySQLRoundTripTests(RoundTrip, unittest.TestCase):
    dialect = appdb.MYSQL
    dsn = MY

    def test_copy_mirror_replaces_the_target(self):
        if not MY_CATDB:
            self.skipTest("QNB_TEST_CATDB_URL (a user that may create qnb_* databases) is required")
        from urllib.parse import urlsplit, urlunsplit
        with closing(self.d.connect(MY_CATDB, default_database=None)) as admin:
            self.d.execute(admin, "CREATE DATABASE IF NOT EXISTS qnb_copy_target")
        target = urlunsplit(urlsplit(MY_CATDB)._replace(path="/qnb_copy_target"))
        with closing(memory(Path(self.tmp.name) / "a.sqlite3")) as mem:
            self.build(mem)
            memdb.ensure_mirror(self.conn, mem, self.d)
            memdb.install_capture(mem)
            with mem:
                mem.execute("INSERT INTO items VALUES (2, 'x', 0.5, NULL, 1)")
            memdb.flush_once(self.conn, mem, dialect=self.d)
        with closing(self.d.connect(target)) as other:
            self.d.drop_mirror(other)
            self.d.create_table(other, "stale_table")
        memdb.copy_mirror(MY, target, self.d)
        with closing(self.d.connect(target)) as other, closing(memory(Path(self.tmp.name) / "c.sqlite3")) as fresh:
            self.assertNotIn("stale_table", self.d.tables(other))
            memdb.hydrate(other, fresh, self.d)
            self.assertEqual([tuple(r) for r in fresh.execute("SELECT id, name FROM items")], [(2, "x")])
            self.d.execute(other, "DROP DATABASE qnb_copy_target")


@unittest.skipUnless(PG and MY and MY_CATDB and importlib.util.find_spec("pymysql"), "both scratch databases are required")
class MigrationTests(unittest.TestCase):
    """The first start on MySQL copies the PostgreSQL data over and leaves PostgreSQL as it was."""

    OWNER = 987654
    DEFINITION = {"name": "S", "entities": ["Item", "Box"], "fks": {"box": ["Item", "Box"]},
                  "attrs": {"label": ["Item", "String"], "ok": ["Item", "Bool"]}, "equations": []}
    ROWS = {"Item": {"a": {"box": "b1", "label": "한글", "ok": True}, "c": {"box": "b1", "label": None, "ok": False}},
            "Box": {"b1": {}}}

    def tearDown(self):
        from qnb import catdb_mysql
        with closing(appdb.POSTGRES.connect(PG)) as conn:
            conn.execute(f'DROP SCHEMA IF EXISTS "qnb_{self.OWNER}_inv" CASCADE')
        conn = catdb_mysql.connect(MY_CATDB)
        with conn.cursor() as cursor:
            cursor.execute(f"DROP DATABASE IF EXISTS `qnb_{self.OWNER}_inv`")
        conn.close()

    def test_first_mysql_start_copies_postgres(self):
        from qnb import catdb_mysql, catdb_store
        pg, my = appdb.POSTGRES, appdb.MYSQL
        with closing(pg.connect(PG)) as conn, closing(my.connect(MY)) as mconn:
            pg.drop_mirror(conn)
            my.drop_mirror(mconn)
        with tempfile.TemporaryDirectory() as td:
            # the data written while QNB ran on PostgreSQL
            with closing(memory(Path(td) / "old.sqlite3")) as old, closing(pg.connect(PG)) as conn:
                old.executescript("CREATE TABLE accounts (id INTEGER PRIMARY KEY, email TEXT NOT NULL UNIQUE, score REAL);"
                                  "INSERT INTO accounts VALUES (1, 'a@x', 1.5), (5, 'b@x', NULL);"
                                  "CREATE TABLE app_secrets (name TEXT PRIMARY KEY, value TEXT NOT NULL);")
                memdb.ensure_mirror(conn, old, pg)
                memdb.install_capture(old)
                memdb.queue_everything(old)
                memdb.flush_once(conn, old, dialect=pg)
            # ...and a categorical database stored on PostgreSQL
            catdb_store.PostgresSession(self.OWNER, PG).apply([{
                "op": "store", "database": "inv", "instance": "I", "schema": self.DEFINITION, "rows": self.ROWS}])
            env = {"QNB_PERSISTENCE": "mysql", "QNB_DATABASE": str(Path(td) / "mem.sqlite3"),
                   "QNB_LEGACY_DATABASE": str(Path(td) / "none.sqlite3"),
                   "QNB_CLOUD_MYSQL_URL": "", "QNB_CLOUD_CATDB_DSN": "", "QNB_CLOUD_POSTGRES_DSN": "",
                   "QNB_CLOUD_CATDB_URL": "", "QNB_LOCAL_MYSQL_URL": MY, "QNB_LOCAL_POSTGRES_DSN": PG,
                   "QNB_LOCAL_CATDB_DSN": PG, "QNB_LOCAL_CATDB_URL": MY_CATDB}
            with patch.dict(os.environ, env), patch.object(dbbackend, "probe", side_effect=lambda b, dialect=None: None), \
                    patch.object(dbbackend, "select", return_value=dbbackend.local_backend()), \
                    patch.object(memdb, "_run"), patch("atexit.register"):
                memdb.bootstrap()
                self.assertIn("migrated from local PostgreSQL (2 rows)", memdb._state["source"])
                memdb.start()
                copied = catdb_mysql.Session(self.OWNER, MY_CATDB).load("inv", "I")
                self.assertEqual(copied["rows"], self.ROWS)
                self.assertEqual(copied["schema"], self.DEFINITION)
                # the marker makes it happen once: databases deleted later never come back from PostgreSQL
                catdb_mysql.Session(self.OWNER, MY_CATDB).drop("inv", "I")
                with closing(memory(os.environ["QNB_DATABASE"])) as mem:
                    self.assertIn("copied 1 instances", mem.execute(
                        "SELECT value FROM app_secrets WHERE name = ?", (memdb.CATDB_MARK,)).fetchone()[0])
                    memdb.migrate_categorical(mem, dbbackend.local_backend())
                self.assertIsNone(catdb_mysql.Session(self.OWNER, MY_CATDB).load("inv", "I"))
            with closing(my.connect(MY)) as mconn, closing(memory(Path(td) / "check.sqlite3")) as check:
                self.assertEqual(memdb.hydrate(mconn, check, my), 3)  # 2 accounts + the marker
                self.assertEqual([tuple(r) for r in check.execute("SELECT rowid, email, score FROM accounts ORDER BY id")],
                                 [(1, "a@x", 1.5), (5, "b@x", None)])
                with self.assertRaises(sqlite3.IntegrityError):  # the UNIQUE constraint came back with the DDL
                    check.execute("INSERT INTO accounts (email) VALUES ('a@x')")
                my.drop_mirror(mconn)
            with closing(pg.connect(PG)) as conn:  # PostgreSQL untouched
                self.assertTrue(memdb.mirror_has_data(conn, pg))
                pg.drop_mirror(conn)


if __name__ == "__main__":
    unittest.main()
