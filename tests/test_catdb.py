import os
import unittest

from qnb import catdb, category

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


@unittest.skipUnless(os.environ.get("QNB_TEST_CATDB_DSN"), "QNB_TEST_CATDB_DSN에 테스트용 PostgreSQL이 필요합니다")
class CategoricalDatabaseStoreTests(unittest.TestCase):
    def setUp(self):
        os.environ["QNB_CATDB_DSN"] = os.environ["QNB_TEST_CATDB_DSN"]
        from qnb import catdb_store
        self.store = catdb_store
        self.session = catdb_store.Session(900000 + os.getpid() % 1000)

    def tearDown(self):
        for db in self.session.overview():
            for inst in db["instances"]:
                self.session.drop(db["name"], inst["name"])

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
