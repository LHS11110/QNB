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

from qnb import dbbackend, memdb

PG = os.environ.get("QNB_TEST_POSTGRES_DSN", "").strip()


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


@unittest.skipUnless(PG, "QNB_TEST_POSTGRES_DSN (a scratch PostgreSQL database) is required")
class PostgresRoundTripTests(unittest.TestCase):
    def setUp(self):
        self.pg = dbbackend.connect(PG)
        self.pg.execute("DROP SCHEMA IF EXISTS qnb_store CASCADE")
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.pg.execute("DROP SCHEMA IF EXISTS qnb_store CASCADE")
        self.pg.close()
        self.tmp.cleanup()

    def test_flush_and_hydrate_round_trip(self):
        with closing(memory(Path(self.tmp.name) / "a.sqlite3")) as mem:
            mem.executescript("""
                CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT NOT NULL, score REAL, data BLOB, flag BOOLEAN);
                CREATE INDEX items_name ON items (name);
                CREATE TABLE log (msg TEXT);
                CREATE TRIGGER items_log AFTER INSERT ON items BEGIN INSERT INTO log VALUES (NEW.name); END;
            """)
            memdb.ensure_mirror(self.pg, mem)
            memdb.install_capture(mem)
            with mem:
                mem.execute("INSERT INTO items VALUES (1, 'a', 1.5, x'00ff', 1)")
                mem.execute("INSERT INTO items VALUES (7, 'b', NULL, NULL, 0)")
                mem.execute("INSERT INTO items VALUES (9, 'gone', 2.0, NULL, 1)")
                mem.execute("UPDATE items SET name = 'a2' WHERE id = 1")
                mem.execute("DELETE FROM items WHERE id = 9")
            self.assertGreater(memdb.flush_once(self.pg, mem), 0)
            self.assertEqual(memdb.flush_once(self.pg, mem), 0)
            # a column added later is mirrored too
            mem.execute("ALTER TABLE items ADD COLUMN note TEXT")
            memdb.ensure_mirror(self.pg, mem)
            with mem:
                mem.execute("UPDATE items SET note = 'hi' WHERE id = 7")
            memdb.flush_once(self.pg, mem)
        self.assertTrue(memdb.mirror_has_data(self.pg))
        with closing(memory(Path(self.tmp.name) / "b.sqlite3")) as fresh:
            self.assertEqual(memdb.hydrate(self.pg, fresh), 2 + 3)  # items + log rows
            rows = [tuple(r) for r in fresh.execute("SELECT rowid, id, name, score, data, flag, note FROM items ORDER BY id")]
            self.assertEqual(rows, [(1, 1, "a2", 1.5, b"\x00\xff", 1, None), (7, 7, "b", None, None, 0, "hi")])
            self.assertEqual({r[0] for r in fresh.execute("SELECT name FROM sqlite_master WHERE type IN ('index', 'trigger')")},
                             {"items_name", "items_log"})
            fresh.execute("INSERT INTO items (name) VALUES ('after')")  # restored trigger still fires
            self.assertEqual(fresh.execute("SELECT count(*) FROM log").fetchone()[0], 4)


if __name__ == "__main__":
    unittest.main()
