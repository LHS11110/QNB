import os
import unittest

from qnb import catdb, category


def setUpModule():
    # The HTTP tests here sign up from one address; start under a fresh per-address signup limit.
    from qnb import ratelimit
    ratelimit.reset_for_tests()


SCHEMA = "\n".join([
    "database hr",
    "schema Emp",
    "  entity Employee, Department",
    "  fk manager : Employee -> Employee",
    "  fk worksIn : Employee -> Department",
    "  fk secretary : Department -> Employee",
    "  attr name : Employee -> String",
    "  attr salary : Employee -> Int",
    "  attr title : Department -> String",
    "  eq bossDept : worksIn ∘ manager = worksIn",
    "  eq secDept : worksIn ∘ secretary = id(Department)",
    "  eq idem : manager ∘ manager = manager",
])

ROWS = "\n".join([
    "instance I : Emp in hr",
    '  Department d1 { title = "Math -- dept", secretary = e1 }',
    '  Department d2 { title = "CS", secretary = e3 }',
    '  Employee e1 { name = "Alan", manager = e1, worksIn = d1 }',
    '  Employee e2 { name = "Ada", manager = e1, worksIn = d1, salary = 10 }',
    '  Employee e3 { name = "Grace", manager = e3, worksIn = d2 }',
])


class FakeStore:
    def __init__(self, stored=None, fail=None):
        self.plans = []
        self.stored = stored or {}
        self.fail = fail

    def apply(self, plan):
        if self.fail:
            raise RuntimeError(self.fail)
        self.plans.append(plan)
        for op in plan:
            key = (op["database"], op["instance"])
            if op["op"] == "store":
                self.stored[key] = {"schema": op["schema"], "rows": op["rows"]}
            else:
                self.stored.pop(key, None)
        return [{"op": op["op"], "database": op["database"], "instance": op["instance"], "tables": []} for op in plan]

    def load(self, database, instance):
        return self.stored.get((database, instance))


def run(src, store=None):
    return category.verify_and_visualize("/db.cat", src, database=store)


def errors(result):
    return [(s["line"], s["hint"]) for s in result["visualization"]["steps"] if s["status"] == "error"]


def instance(result, name):
    return next(i for i in result["visualization"]["database"]["instances"] if i["name"] == name)


def table(result, inst, entity):
    t = next(t for t in instance(result, inst)["tables"] if t["entity"] == entity)
    return {row[0]: row[1:] for row in t["rows"]}


class CategoricalDatabaseTests(unittest.TestCase):
    def test_instance_is_checked_and_planned_for_the_designated_database(self):
        store = FakeStore()
        res = run(SCHEMA + "\n" + ROWS, store)
        self.assertEqual(res["exitCode"], 0, errors(res))
        self.assertEqual(len(store.plans), 1)
        op = store.plans[0][0]
        self.assertEqual((op["op"], op["database"], op["instance"]), ("store", "hr", "I"))
        self.assertEqual(op["rows"]["Employee"]["e2"], {"manager": "e1", "worksIn": "d1", "name": "Ada", "salary": 10})
        self.assertEqual(op["rows"]["Department"]["d1"]["title"], "Math -- dept")
        self.assertEqual(op["schema"]["fks"]["worksIn"], ["Employee", "Department"])
        self.assertIn("persist", [s["id"] for s in res["visualization"]["pipeline"]])
        self.assertIn("Emp", {o["category"] for o in res["visualization"]["objects"]})

    def test_schema_path_equations_are_laws_for_the_prover(self):
        src = SCHEMA + "\n" + "\n".join([
            "theorem twice : worksIn ∘ manager ∘ manager = worksIn by",
            "  rw [Emp.bossDept]",
            "  rw [Emp.bossDept]",
            "  rfl",
        ])
        res = run(src)
        self.assertEqual(res["exitCode"], 0, errors(res))
        self.assertTrue(res["visualization"]["theorems"][0]["verified"])

    def test_path_equation_violation_points_at_the_row(self):
        src = SCHEMA + "\n" + ROWS.replace("manager = e1, worksIn = d1, salary", "manager = e3, worksIn = d1, salary")
        res = run(src, FakeStore())
        self.assertEqual(res["exitCode"], 1)
        (line, hint), = errors(res)
        self.assertIn("bossDept", hint)
        self.assertIn("e2", hint)
        self.assertIn("Ada", (SCHEMA + "\n" + ROWS).split("\n")[line - 1])

    def test_dangling_foreign_key_and_type_errors(self):
        res = run(SCHEMA + "\n" + ROWS.replace("secretary = e3", "secretary = e9"))
        self.assertIn("e9", errors(res)[0][1])
        res = run(SCHEMA + "\n" + ROWS.replace("salary = 10", 'salary = "ten"'))
        self.assertIn("Int", errors(res)[0][1])
        res = run(SCHEMA + "\n" + ROWS.replace(", worksIn = d2", ""))
        self.assertIn("worksIn", errors(res)[0][1])

    def test_store_is_skipped_when_proofs_fail_and_required_when_saving(self):
        store = FakeStore()
        res = run(SCHEMA + "\n" + ROWS + "\ntheorem bad : manager = manager ∘ manager by\n  rfl", store)
        self.assertEqual(res["exitCode"], 1)
        self.assertEqual(store.plans, [])
        res = run(SCHEMA + "\n" + ROWS, None)
        self.assertEqual(res["exitCode"], 1)
        self.assertIn("QNB_CATDB_DSN", res["outputs"][0]["text"])
        res = run(SCHEMA + "\n" + ROWS, FakeStore(fail="disk full"))
        self.assertEqual(res["exitCode"], 1)
        self.assertIn("disk full", res["outputs"][0]["text"])
        res = run(SCHEMA.replace("database hr\n", "") + "\n" + ROWS, FakeStore())
        self.assertIn("database hr", errors(res)[0][1])

    def test_delta_migration(self):
        src = SCHEMA + "\n" + ROWS + "\n" + "\n".join([
            "schema Flat",
            "  entity Person",
            "  fk boss : Person -> Person",
            "  attr label : Person -> String",
            "  attr dept : Person -> String",
            "mapping F : Flat -> Emp",
            "  entity Person -> Employee",
            "  fk boss -> manager",
            "  attr label -> name",
            "  attr dept -> title ∘ worksIn",
            "instance P : Flat := delta F I in hr",
        ])
        store = FakeStore()
        res = run(src, store)
        self.assertEqual(res["exitCode"], 0, errors(res))
        rows = table(res, "P", "Person")
        self.assertEqual(rows["e2"], ["e1", "Ada", "Math -- dept"])
        self.assertEqual([op["instance"] for op in store.plans[0]], ["I", "P"])

    def test_sigma_chase_quotients_by_target_equations(self):
        src = SCHEMA + "\n" + "\n".join([
            "schema People",
            "  entity Person",
            "  attr name : Person -> String",
            "mapping G : People -> Emp",
            "  entity Person -> Employee",
            "instance P : People",
            '  Person a { name = "A" }',
            "instance Q : Emp := sigma G P",
        ])
        res = run(src)
        self.assertEqual(res["exitCode"], 0, errors(res))
        employees = table(res, "Q", "Employee")
        departments = table(res, "Q", "Department")
        # a, manager(a), the secretary of a's department, and that secretary's manager
        self.assertEqual(len(employees), 4)
        self.assertEqual(len(departments), 1)
        self.assertEqual(employees["a"][2], "A")
        self.assertEqual(employees["a"][1], employees[employees["a"][0]][1])  # worksIn ∘ manager = worksIn

    def test_sigma_without_closing_equations_is_rejected(self):
        src = SCHEMA.replace("  eq idem : manager ∘ manager = manager\n", "").replace("\n  eq idem : manager ∘ manager = manager", "") + "\n" + "\n".join([
            "schema One",
            "  entity Pt",
            "mapping G : One -> Emp",
            "  entity Pt -> Employee",
            "instance P : One",
            "  Pt a",
            "instance Q : Emp := sigma G P",
        ])
        res = run(src)
        self.assertIn("수렴하지", errors(res)[0][1])

    def test_load_from_store_checks_schema(self):
        store = FakeStore()
        self.assertEqual(run(SCHEMA + "\n" + ROWS, store)["exitCode"], 0)
        res = run(SCHEMA + "\ninstance J : Emp from hr.I\n", store)
        self.assertEqual(res["exitCode"], 0, errors(res))
        self.assertEqual(table(res, "J", "Employee")["e3"][0], "e3")
        other = SCHEMA.replace("  attr salary : Employee -> Int\n", "")
        res = run(other + "\ninstance J : Emp from hr.I\n", store)
        self.assertIn("스키마", errors(res)[0][1])
        res = run("database hr\ndrop I from hr\n", store)
        self.assertEqual(res["exitCode"], 0)
        self.assertNotIn(("hr", "I"), store.stored)

    def test_split_blocks_keeps_strings_and_category_lines(self):
        blocks, consumed = catdb.split_blocks([
            "category C",
            "schema S",
            '  entity A -- comment',
            "/- schema Hidden -/",
            "instance I : S",
            '  A x',
            "object X : C",
        ])
        self.assertEqual(sorted(blocks), [2, 5])
        self.assertEqual(blocks[2][1], [(3, "entity A")])
        self.assertEqual(consumed, {3, 6})
        self.assertEqual(catdb.strip_comment('A x { s = "a--b" } -- note'), 'A x { s = "a--b" }')

    def test_pi_cartesian_product_and_equijoin(self):
        # (a) Discrete Cartesian product |A| x |B|, (b) Shared attribute equijoin, (c) Identity mapping preservation
        src = "\n".join([
            "schema Pairs",
            "  entity A, B",
            "  attr k1 : A -> String",
            "  attr k2 : B -> String",
            "schema Joined",
            "  entity P",
            "  attr k : P -> String",
            "mapping Join : Pairs -> Joined",
            "  entity A -> P",
            "  entity B -> P",
            "  attr k1 -> k",
            "  attr k2 -> k",
            "schema Prod",
            "  entity AB",
            "  attr c1 : AB -> String",
            "  attr c2 : AB -> String",
            "mapping Merge : Pairs -> Prod",
            "  entity A -> AB",
            "  entity B -> AB",
            "  attr k1 -> c1",
            "  attr k2 -> c2",
            "instance X : Pairs",
            '  A a1 { k1 = "x" }',
            '  A a2 { k1 = "y" }',
            '  B b1 { k2 = "x" }',
            '  B b2 { k2 = "z" }',
            "instance J : Joined := pi Join X",
            "instance C : Prod := pi Merge X",
            "mapping IdPairs : Pairs -> Pairs",
            "  entity A -> A",
            "  entity B -> B",
            "instance Same : Pairs := pi IdPairs X",
        ])
        res = run(src)
        self.assertEqual(res["exitCode"], 0, errors(res))
        self.assertEqual(table(res, "J", "P"), {"a1:b1": ["x"]})
        self.assertEqual(set(table(res, "C", "AB")), {"a1:b1", "a1:b2", "a2:b1", "a2:b2"})
        self.assertEqual(table(res, "Same", "A"), {"a1": ["x"], "a2": ["y"]})

        # Foreign-key pullback equijoin via Dept-matched pairs:
        fk_join = SCHEMA + "\n" + ROWS + "\n" + "\n".join([
            "schema Emp2",
            "  entity E1, E2, D",
            "  fk d1 : E1 -> D",
            "  fk d2 : E2 -> D",
            "mapping F2 : Emp2 -> Emp",
            "  entity E1 -> Employee",
            "  entity E2 -> Employee",
            "  entity D -> Department",
            "  fk d1 -> worksIn",
            "  fk d2 -> worksIn",
            "instance E2I : Emp2 := delta F2 I",
            "schema LeftRight",
            "  entity L, R, D",
            "  fk ld : L -> D",
            "  fk rd : R -> D",
            "mapping ToD : LeftRight -> Emp2",
            "  entity L -> E1",
            "  entity R -> E2",
            "  entity D -> D",
            "  fk ld -> d1",
            "  fk rd -> d2",
            "instance LR : LeftRight := delta ToD E2I",
            "schema SameD",
            "  entity Pair, D",
            "  fk d : Pair -> D",
            "mapping Collapse : LeftRight -> SameD",
            "  entity L -> Pair",
            "  entity R -> Pair",
            "  entity D -> D",
            "  fk ld -> d",
            "  fk rd -> d",
            "instance Co : SameD := pi Collapse LR",
        ])
        res2 = run(fk_join, FakeStore())
        self.assertEqual(res2["exitCode"], 0, res2["outputs"])
        # d1 has {e1, e2} -> 2x2=4 pairs; d2 has {e3} -> 1x1=1 pair; total = 5 pairs
        self.assertEqual(len(table(res2, "Co", "Pair")), 5)

    def test_pi_unclosed_cycle_is_rejected(self):
        src = "\n".join([
            "schema Src",
            "  entity A",
            "schema Cyc",
            "  entity X",
            "  fk step : X -> X",
            "mapping G : Src -> Cyc",
            "  entity A -> X",
            "instance I : Src",
            "  A a1",
            "instance Q : Cyc := pi G I",
        ])
        res = run(src)
        self.assertEqual(res["exitCode"], 1)
        self.assertIn("수렴하지", errors(res)[0][1])

    def test_composite_migration_and_migrate_statement(self):
        src = SCHEMA + "\n" + ROWS + "\n" + "\n".join([
            "schema Mid",
            "  entity Person, Dept",
            "  fk works : Person -> Dept",
            "  attr pname : Person -> String",
            "  attr dtitle : Dept -> String",
            "mapping F : Mid -> Emp",
            "  entity Person -> Employee",
            "  entity Dept -> Department",
            "  fk works -> worksIn",
            "  attr pname -> name",
            "  attr dtitle -> title",
            "schema Emp_v2",
            "  entity Person, Dept",
            "  fk works : Person -> Dept",
            "  attr pname : Person -> String",
            "  attr dtitle : Dept -> String",
            "  attr badge : Person -> String",
            "mapping Evolve : Mid -> Emp_v2",
            "  entity Person -> Person",
            "  entity Dept -> Dept",
            "  fk works -> works",
            "  attr pname -> pname",
            "  attr dtitle -> dtitle",
            "instance M : Mid := delta F I",
            "instance Evol1 : Emp_v2 := sigma Evolve (delta F I)",
            "migrate hr.I to hr.Migrated using sigma Evolve ∘ delta F",
        ])
        store = FakeStore()
        res = run(src, store)
        self.assertEqual(res["exitCode"], 0, errors(res))
        self.assertEqual(table(res, "Evol1", "Person")["e2"], ["d1", "Ada", None])
        self.assertEqual(table(res, "Migrated", "Person")["e2"], ["d1", "Ada", None])
        mig_step = next(s for s in res["visualization"]["steps"] if s["tactic"] == "migrate")
        self.assertEqual(mig_step["dbDiagram"]["kind"], "migration")
        self.assertEqual(mig_step["dbDiagram"]["operator"], "Σ_Evolve ∘ Δ_F")
        stored_op = next(op for op in store.plans[0] if op["instance"] == "Migrated")
        self.assertEqual(stored_op["migration"]["operator"], "Σ_Evolve ∘ Δ_F")

        # In-place schema evolution: `migrate hr.I using sigma Evolve`
        src_inplace = "\n".join([
            "database hr",
            "schema V1",
            "  entity Item",
            "  attr title : Item -> String",
            "schema V2",
            "  entity Item, Tag",
            "  fk tag : Item -> Tag",
            "  attr title : Item -> String",
            "mapping EvolveV : V1 -> V2",
            "  entity Item -> Item",
            "  attr title -> title",
            "migrate hr.V1Inst using sigma EvolveV",
        ])
        store2 = FakeStore({("hr", "V1Inst"): {
            "schema": {"name": "V1", "entities": ["Item"], "fks": {}, "attrs": {"title": ["Item", "String"]}, "equations": []},
            "rows": {"Item": {"x1": {"title": "Alpha"}}},
        }})
        res2 = run(src_inplace, store2)
        self.assertEqual(res2["exitCode"], 0, errors(res2))
        self.assertEqual(store2.stored[("hr", "V1Inst")]["schema"]["name"], "V2")
        self.assertEqual(len(store2.stored[("hr", "V1Inst")]["rows"]["Tag"]), 1)  # Skolem tag generated
        mig_step2 = next(s for s in res2["visualization"]["steps"] if s["tactic"] == "migrate")
        self.assertEqual(mig_step2["dbDiagram"]["report"]["adjunction"]["skolemCount"], 1)
        self.assertFalse(mig_step2["dbDiagram"]["report"]["adjunction"]["lossless"])


@unittest.skipUnless(os.environ.get("QNB_TEST_CATDB_DSN"), "QNB_TEST_CATDB_DSN에 테스트용 PostgreSQL이 필요합니다")
class CategoricalDatabaseStoreTests(unittest.TestCase):
    def setUp(self):
        import secrets
        os.environ["QNB_CATDB_DSN"] = os.environ["QNB_TEST_CATDB_DSN"]
        from qnb import catdb_store
        self.store = catdb_store
        self.session = catdb_store.Session(910000 + secrets.randbelow(80000))

    def tearDown(self):
        import psycopg
        with psycopg.connect(self.store.dsn(), autocommit=True) as conn:
            for db in self.session.overview():
                for inst in db["instances"]:
                    self.session.drop(db["name"], inst["name"])
                conn.execute(f'DROP SCHEMA IF EXISTS "{db["namespace"]}" CASCADE')

    def test_tables_round_trip_and_in_database_equation_check(self):
        res = run(SCHEMA + "\n" + ROWS, self.session)
        self.assertEqual(res["exitCode"], 0, res["outputs"])
        (db,) = self.session.overview()
        self.assertEqual(db["instances"][0]["rowCounts"], {"Employee": 3, "Department": 2})
        page = self.session.rows("hr", "I", "Employee")
        self.assertEqual(page["columns"], ["id", "manager", "worksIn", "name", "salary"])
        self.assertEqual(page["total"], 3)
        self.assertTrue(self.session.check("hr", "I")["ok"])
        res = run(SCHEMA + "\ninstance J : Emp from hr.I in hr\n", self.session)
        self.assertEqual(res["exitCode"], 0, res["outputs"])
        import psycopg
        with psycopg.connect(self.store.dsn(), autocommit=True) as conn:
            conn.execute(f'UPDATE "{db["namespace"]}"."I.Employee" SET manager = %s WHERE id = %s', ("e3", "e2"))
        report = self.session.check("hr", "I")
        self.assertFalse(report["ok"])
        self.assertEqual({v["equation"] for v in report["violations"]}, {"bossDept"})

    def test_pi_and_migrations_catalog_round_trip(self):
        res = run(SCHEMA + "\n" + ROWS, self.session)
        self.assertEqual(res["exitCode"], 0, res["outputs"])
        mig_src = SCHEMA + "\n" + "\n".join([
            "schema Flat",
            "  entity Person",
            "  attr label : Person -> String",
            "mapping F : Flat -> Emp",
            "  entity Person -> Employee",
            "  attr label -> name",
        ])
        dry = catdb.run_migration_request(
            mig_src,
            [{"op": "delta", "mapping": "F"}],
            source_database="hr",
            source_instance="I",
            target_database="hr",
            target_instance="PeopleFlat",
            store=self.session,
            dry_run=True,
        )
        self.assertTrue(dry["dryRun"])
        self.assertEqual(dry["report"]["targetTotal"], 3)
        self.assertIsNone(self.session.load("hr", "PeopleFlat"))

        live = catdb.run_migration_request(
            mig_src,
            [{"op": "delta", "mapping": "F"}],
            source_database="hr",
            source_instance="I",
            target_database="hr",
            target_instance="PeopleFlat",
            store=self.session,
            dry_run=False,
        )
        self.assertFalse(live["dryRun"])
        self.assertIsNotNone(self.session.load("hr", "PeopleFlat"))
        migs = self.session.migrations("hr")
        self.assertEqual(len(migs), 1)
        self.assertEqual(migs[0]["operator"], "Δ_F")
        self.assertEqual(migs[0]["targetInstance"], "PeopleFlat")
        (db,) = self.session.overview()
        self.assertEqual(len(db["migrations"]), 1)


class CategoricalDatabaseApiTests(unittest.TestCase):
    def test_catdb_migrate_endpoint_dry_run(self):
        import importlib.util
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        if importlib.util.find_spec("flask") is None:
            self.skipTest("Flask is required")
        from qnb import store
        from qnb.app import app

        src = "\n".join([
            "schema Src",
            "  entity Person",
            "  attr name : Person -> String",
            "schema Dst",
            "  entity Person, Org",
            "  fk org : Person -> Org",
            "  attr name : Person -> String",
            "mapping F : Src -> Dst",
            "  entity Person -> Person",
            "  attr name -> name",
            "instance P : Src",
            '  Person a1 { name = "Alice" }',
        ])
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
            "QNB_DATABASE": str(Path(folder) / "qnb.sqlite3"),
        }):
            store.initialize()
            client = app.test_client()
            self.assertEqual(client.post("/api/signup", json={
                "email": "catdb@example.test", "password": "password123",
            }).status_code, 200)
            with store.database() as db:
                db.execute("UPDATE accounts SET email_verified = 1")
            res = client.post("/api/catdb/migrate", json={
                "source": src,
                "sourceInstance": "P",
                "targetInstance": "Q",
                "steps": [{"op": "sigma", "mapping": "F"}],
                "dryRun": True,
            })
            self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
            body = res.get_json()
            self.assertTrue(body["ok"])
            self.assertEqual(body["report"]["operator"], "Σ_F")
            self.assertEqual(body["report"]["adjunction"]["skolemCount"], 1)


if __name__ == "__main__":
    unittest.main()


class CategoricalDatabaseDiagramTests(unittest.TestCase):
    def test_schema_mapping_and_instance_steps_carry_diagrams(self):
        src = SCHEMA + "\n" + ROWS + "\n" + "\n".join([
            "schema Flat",
            "  entity Person",
            "  attr label : Person -> String",
            "mapping F : Flat -> Emp",
            "  entity Person -> Employee",
            "  attr label -> name",
            "instance P : Flat := delta F I",
        ])
        steps = {s["tactic"] + ":" + str(s["line"]): s for s in run(src, FakeStore())["visualization"]["steps"]}
        schema = next(s for k, s in steps.items() if k.startswith("schema:"))["dbDiagram"]
        self.assertEqual(schema["kind"], "schema")
        (frame,) = schema["frames"]
        self.assertEqual({n["id"] for n in frame["nodes"] if n["kind"] == "entity"}, {"Employee", "Department"})
        self.assertIn({"id": "worksIn", "math": "worksIn", "source": "Employee", "target": "Department", "kind": "fk"}, frame["edges"])
        self.assertEqual([c["name"] for c in schema["equations"]], ["bossDept", "secDept", "idem"])
        self.assertTrue(all(c["diagram"]["commutes"] for c in schema["equations"]))

        inst = next(s for k, s in steps.items() if k.startswith("instance:") and "I" in s["hint"].split("`")[1])["dbDiagram"]
        employee = next(n for n in inst["frames"][0]["nodes"] if n["id"] == "Employee")
        self.assertEqual(employee["sub"], "{e1, e2, e3}  |3|")
        self.assertTrue(all(c["holds"] for c in inst["equations"]))

        mapping = next(s for k, s in steps.items() if k.startswith("mapping:"))["dbDiagram"]
        self.assertEqual(mapping["objectMap"], [["Person", "Employee"]])
        self.assertEqual(mapping["arrowMap"], [{"name": "label", "image": "name", "kind": "attr"}])
        self.assertEqual([f["name"] for f in mapping["frames"]], ["Flat", "Emp"])


@unittest.skipUnless(os.environ.get("QNB_TEST_CATDB_URL"), "QNB_TEST_CATDB_URL에 테스트용 MySQL이 필요합니다")
class MySQLCategoricalDatabaseStoreTests(unittest.TestCase):
    """The MySQL store (QNB_PERSISTENCE=mysql): same behavior as the PostgreSQL one, and atomic runs."""

    def setUp(self):
        import secrets
        from unittest.mock import patch
        self.env = patch.dict(os.environ, {"QNB_PERSISTENCE": "mysql", "QNB_CATDB_URL": os.environ["QNB_TEST_CATDB_URL"]})
        self.env.start()
        from qnb import catdb_mysql, catdb_store
        self.mysql = catdb_mysql
        self.session = catdb_store.Session(910000 + secrets.randbelow(80000))
        self.assertIsInstance(self.session, catdb_mysql.Session)

    def tearDown(self):
        conn = self.mysql.connect(os.environ["QNB_TEST_CATDB_URL"])
        with conn.cursor() as cursor:
            cursor.execute("SELECT schema_name FROM information_schema.schemata WHERE schema_name LIKE %s",
                           (f"qnb\\_{self.session.owner}\\_%",))
            for (name,) in cursor.fetchall():
                cursor.execute(f"DROP DATABASE `{name}`")
        conn.close()
        self.env.stop()

    def sql(self, statement, params=None):
        conn = self.mysql.connect(os.environ["QNB_TEST_CATDB_URL"])
        try:
            with conn.cursor() as cursor:
                cursor.execute(statement, params)
                return cursor.fetchall()
        finally:
            conn.close()

    def tables(self, ns):
        return {r[0] for r in self.sql("SELECT table_name FROM information_schema.tables WHERE table_schema = %s", (ns,))}

    def test_tables_round_trip_and_in_database_equation_check(self):
        res = run(SCHEMA + "\n" + ROWS, self.session)
        self.assertEqual(res["exitCode"], 0, res["outputs"])
        (db,) = self.session.overview()
        self.assertEqual(db["instances"][0]["rowCounts"], {"Employee": 3, "Department": 2})
        self.assertEqual(self.tables(db["namespace"]),
                         {"I.Employee", "I.Department", "I$violations", "_qnb_instances", "_qnb_migrations"})
        page = self.session.rows("hr", "I", "Employee")
        self.assertEqual(page["columns"], ["id", "manager", "worksIn", "name", "salary"])
        self.assertEqual((page["total"], page["rows"][1]), (3, ["e2", "e1", "d1", "Ada", 10]))
        self.assertEqual(self.session.load("hr", "I")["rows"]["Department"]["d1"],
                         {"secretary": "e1", "title": "Math -- dept"})
        self.assertTrue(self.session.check("hr", "I")["ok"])
        res = run(SCHEMA + "\ninstance J : Emp from hr.I in hr\n", self.session)
        self.assertEqual(res["exitCode"], 0, res["outputs"])
        self.sql(f'UPDATE `{db["namespace"]}`.`I.Employee` SET manager = %s WHERE id = %s', ("e3", "e2"))
        report = self.session.check("hr", "I")
        self.assertFalse(report["ok"])
        self.assertEqual({v["equation"] for v in report["violations"]}, {"bossDept"})
        # foreign keys are enforced once the run is over
        from pymysql.err import IntegrityError
        with self.assertRaises(IntegrityError):
            self.sql(f'INSERT INTO `{db["namespace"]}`.`I.Employee` (id, manager, worksIn) VALUES ("x", "e1", "nope")')

    def test_failed_run_changes_nothing(self):
        res = run(SCHEMA + "\n" + ROWS, self.session)
        self.assertEqual(res["exitCode"], 0, res["outputs"])
        before = self.session.load("hr", "I")
        ns = self.session.overview()[0]["namespace"]
        tables_before = self.tables(ns)
        changed = {"schema": before["schema"], "rows": {**before["rows"], "Department": {
            **before["rows"]["Department"], "d2": {"secretary": "e3", "title": "Changed"}}}}
        dangling = {"schema": before["schema"], "rows": {"Department": {"d9": {"secretary": "ghost", "title": "x"}},
                                                         "Employee": {}}}
        plan = [{"op": "store", "database": "hr", "instance": "I", **changed},
                {"op": "store", "database": "hr", "instance": "K", **dangling}]
        from qnb.catdb_store import StoreError
        with self.assertRaises(StoreError) as caught:
            self.session.apply(plan)
        self.assertIn("ghost", str(caught.exception))
        self.assertEqual(self.session.load("hr", "I"), before)       # replaced tables came back
        self.assertIsNone(self.session.load("hr", "K"))
        self.assertEqual(self.tables(ns), tables_before)             # nothing new, nothing renamed aside
        self.assertTrue(self.session.check("hr", "I")["ok"])
        # a successful replacement leaves no retired tables behind
        self.session.apply(plan[:1])
        self.assertEqual(self.session.load("hr", "I")["rows"]["Department"]["d2"]["title"], "Changed")
        self.assertEqual(self.tables(ns), tables_before)
        self.assertEqual(self.session.drop("hr", "I")["existed"], True)
        self.assertEqual(self.tables(ns), {"_qnb_instances", "_qnb_migrations"})

    def test_bool_float_and_long_names(self):
        src = "\n".join([
            "database flags",
            "schema S",
            "  entity Item",
            "  attr ok : Item -> Bool",
            "  attr weight : Item -> Float",
            "instance I : S in flags",
            "  Item a { ok = true, weight = 1.5 }",
            "  Item b { ok = false }",
        ])
        res = run(src, self.session)
        self.assertEqual(res["exitCode"], 0, res["outputs"])
        self.assertEqual(self.session.load("flags", "I")["rows"]["Item"],
                         {"a": {"ok": True, "weight": 1.5}, "b": {"ok": False, "weight": None}})
        self.assertEqual(self.session.rows("flags", "I", "Item")["rows"], [["a", True, 1.5], ["b", False, None]])
        self.assertEqual(self.mysql.table_name("x" * 40, "y" * 23), "x" * 40 + "." + "y" * 23)  # 64 characters

    def test_pi_and_migrations_catalog_round_trip(self):
        res = run(SCHEMA + "\n" + ROWS, self.session)
        self.assertEqual(res["exitCode"], 0, res["outputs"])
        mig_src = SCHEMA + "\n" + "\n".join([
            "schema Flat", "  entity Person", "  attr label : Person -> String",
            "mapping F : Flat -> Emp", "  entity Person -> Employee", "  attr label -> name",
        ])
        live = catdb.run_migration_request(mig_src, [{"op": "delta", "mapping": "F"}], source_database="hr",
                                           source_instance="I", target_database="hr", target_instance="PeopleFlat",
                                           store=self.session, dry_run=False)
        self.assertFalse(live["dryRun"])
        self.assertEqual(len(self.session.load("hr", "PeopleFlat")["rows"]["Person"]), 3)
        migs = self.session.migrations("hr")
        self.assertEqual([(m["operator"], m["targetInstance"]) for m in migs], [("Δ_F", "PeopleFlat")])
        self.assertIsInstance(migs[0]["mapping"], dict)
        (db,) = self.session.overview()
        self.assertEqual(len(db["migrations"]), 1)
