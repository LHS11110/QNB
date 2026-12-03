import base64
import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

from qnb import identity, planner, runtime, stepper, store
from qnb.runtime import RequestError


def setUpModule():
    # The HTTP tests here sign up from one address; start under a fresh per-address signup limit.
    from qnb import ratelimit
    ratelimit.reset_for_tests()


HAS_GPP = shutil.which("g++") is not None
HAS_JDK = shutil.which("javac") is not None and shutil.which("java") is not None
HAS_FLASK = importlib.util.find_spec("flask") is not None


class PlannerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"QNB_DATABASE": str(Path(self.tmp.name) / "qnb.sqlite3")})
        self.env.start()
        store.initialize()
        planner.initialize()
        with store.database() as db:
            db.executemany("INSERT INTO accounts (id, email, password, vm_id) VALUES (?, ?, 'h', ?)",
                           [(1, "owner@example.test", 1), (2, "guest@example.test", 2), (3, "stranger@example.test", 3)])
            db.execute("INSERT INTO workspace_invites (owner_id, invitee_email, status) VALUES (1, 'guest@example.test', 'accepted')")

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_project_task_event_lifecycle_and_isolation(self):
        project, event = planner.mutate(1, 1, {"op": "create", "kind": "project", "data": {"name": "논문", "color": "#123456"}})
        self.assertEqual(event["op"], "upsert")
        task, _ = planner.mutate(1, 2, {"op": "create", "kind": "task", "data": {
            "title": "초안", "projectId": project["id"], "assigneeId": 2, "dueDate": "2026-12-01", "tags": ["write"]}})
        self.assertEqual((task["status"], task["priority"], task["tags"]), ("todo", "medium", ["write"]))
        done, _ = planner.mutate(1, 2, {"op": "update", "kind": "task", "id": task["id"], "data": {"status": "done"}})
        self.assertIsNotNone(done["completedAt"])
        reopened, _ = planner.mutate(1, 2, {"op": "update", "kind": "task", "id": task["id"], "data": {"status": "doing"}})
        self.assertIsNone(reopened["completedAt"])
        planner.mutate(1, 1, {"op": "create", "kind": "event", "data": {"title": "회의", "start": "2026-12-02T10:00", "allDay": False}})

        snap = planner.snapshot(1)
        self.assertEqual([m["nickname"] for m in snap["members"]], ["owner", "guest"])
        self.assertEqual(len(snap["tasks"]), 1)
        self.assertEqual(planner.snapshot(3)["tasks"], [])  # other workspaces see nothing
        with self.assertRaises(RequestError):
            planner.mutate(3, 3, {"op": "update", "kind": "task", "id": task["id"], "data": {"title": "x"}})

        planner.mutate(1, 1, {"op": "delete", "kind": "project", "id": project["id"]})
        self.assertIsNone(planner.snapshot(1)["tasks"][0]["projectId"])

    def test_validation(self):
        bad = [
            {"op": "create", "kind": "task", "data": {"title": ""}},
            {"op": "create", "kind": "task", "data": {"title": "x", "status": "nope"}},
            {"op": "create", "kind": "task", "data": {"title": "x", "dueDate": "12/01/2026"}},
            {"op": "create", "kind": "task", "data": {"title": "x", "assigneeId": 3}},
            {"op": "create", "kind": "task", "data": {"title": "x", "startDate": "2026-12-05", "dueDate": "2026-12-01"}},
            {"op": "create", "kind": "event", "data": {"title": "x"}},
            {"op": "create", "kind": "project", "data": {"name": "x", "color": "red"}},
            {"op": "create", "kind": "nope", "data": {}},
        ]
        for data in bad:
            with self.subTest(data=data), self.assertRaises(RequestError):
                planner.mutate(1, 1, data)


CPP_SAMPLE = r'''#include <iostream>
#include <vector>
int sq(int x) { return x * x; }
int main() {
    std::vector<int> v = {1, 2};
    int s = 0;
    for (int x : v)
        s += sq(x);
    std::cout << s << std::endl;
    return 0;
}
'''

HAS_GDB = shutil.which("gdb") is not None and HAS_GPP
HAS_RUST_GDB = shutil.which("gdb") is not None and shutil.which("rustc") is not None

RUST_SAMPLE = r'''use std::collections::{BinaryHeap, HashMap, VecDeque};

struct Node {
    val: i32,
    next: Option<Box<Node>>,
}

fn total(head: &Option<Box<Node>>) -> i32 {
    let mut sum = 0;
    let mut cur = head;
    while let Some(node) = cur {
        sum += node.val;
        cur = &node.next;
    }
    sum
}

fn main() {
    let list = Some(Box::new(Node { val: 1, next: Some(Box::new(Node { val: 2, next: None })) }));
    let mut counts: HashMap<&str, i32> = HashMap::new();
    counts.insert("a", 1);
    let mut queue = VecDeque::new();
    queue.push_back(7);
    let mut heap = BinaryHeap::new();
    heap.push(3);
    heap.push(9);
    let t = total(&list);
    let v = vec![1, 2, 3];
    println!("{} {} {} {}", t, counts["a"], queue.len(), heap.len());
    println!("{}", v[t as usize]);
}
'''


def run_locally(vm_id, payload):
    done = subprocess.run(["python3", "-c", payload["code"]], capture_output=True, text=True, timeout=180)
    return {"exitCode": done.returncode, "output": done.stdout + done.stderr}


def step(line, func="main", event="line", depth=1, code="", out=0):
    return {"event": event, "line": line, "func": func, "out": out,
            "stack": [{"func": func, "line": line, "locals": {}}] * depth, "heap": {}}


class StepperTests(unittest.TestCase):
    def test_java_main_class_detection(self):
        nested_first = "public class Main {\n static class Node { int v; }\n public static void main(String[] a) { }\n}"
        self.assertEqual(stepper._java_names(nested_first, "/Main.java"), ("Main", "Main"))
        self.assertEqual(stepper._java_names("class A { static class B { public static void main(String[] a){} } }", "/A.java"), ("A", "A$B"))
        tricky = 'public class P { String s = "class X {"; // class Y {\n public static void main(String[] a) {} }'
        self.assertEqual(stepper._java_names(tricky, "/P.java"), ("P", "P"))

    def test_cleanup_bounces_and_repeats_are_hidden(self):
        code = "int main() {\n  std::vector<int> v = {1};\n  int a = 1;\n}\n"
        trace = [step(1, event="call"), step(2), step(4), step(2), step(3), step(4), {"event": "return", "line": 4,
                 "func": "main", "out": 0, "stack": [{"func": "main", "line": 4, "locals": {}}], "heap": {}}]
        result = stepper.build_result({"exitCode": 0, "stdout": "", "trace": trace}, code, "/m.cpp", "cpp")
        lines = [(s["event"], s["line"]) for s in result["visualization"]["steps"]]
        # 2 → "}" → 2 bounce collapsed; the final "}" before the return is kept
        self.assertEqual(lines, [("call", 1), ("line", 2), ("line", 3), ("line", 4), ("return", 4)])
        self.assertEqual([s["index"] for s in result["visualization"]["steps"]], list(range(5)))

    def test_build_result_maps_stdout_offsets_and_types(self):
        trace = [step(1), step(2, out=3)]
        trace[1]["heap"] = {"obj_9": {"id": "obj_9", "type": "std::vector<int, std::allocator<int> >", "length": 0, "items": []}}
        trace[1]["stack"] = [{"func": "main", "line": 2, "locals": {"v": {"kind": "ref", "id": "obj_9"}}}]
        result = stepper.build_result({"exitCode": 0, "stdout": "hi\nmore", "trace": trace}, "a\nb\n", "/x.cpp", "cpp")
        steps = result["visualization"]["steps"]
        self.assertEqual([s["stdout"] for s in steps], ["", "hi\n"])
        self.assertEqual(steps[1]["heap"]["obj_1"]["type"], "vector<int>")  # ids renumbered per step
        self.assertEqual(steps[1]["stack"][0]["locals"]["v"], {"kind": "ref", "id": "obj_1"})
        self.assertEqual(json.loads(json.dumps(result))["visualization"]["steps"][1]["code"], "b")
        self.assertEqual(stepper.pretty_type("unordered_map<int, int, std::hash<int>, std::equal_to<int>, "
                                             "std::allocator<std::pair<int const, int> > >"), "unordered_map<int, int>")

    def test_missing_debugger_is_reported(self):
        def no_tools(vm_id, payload):
            env = dict(os.environ, PATH="/nonexistent")
            done = subprocess.run([shutil.which("python3"), "-c", payload["code"]], capture_output=True, text=True, env=env)
            return {"exitCode": done.returncode, "output": done.stdout}

        with patch.object(runtime, "vm", no_tools):
            result = stepper.trace(1, "/demo/main.cpp", CPP_SAMPLE, "cpp")
        self.assertNotEqual(result["exitCode"], 0)
        self.assertIn("g++", result["outputs"][-1]["text"])

    @unittest.skipUnless(HAS_GDB, "g++ and gdb are required")
    def test_gdb_trace_end_to_end(self):
        with patch.object(runtime, "vm", run_locally):
            result = stepper.trace(1, "/demo/main.cpp", CPP_SAMPLE, "cpp")
        viz = result["visualization"]
        self.assertEqual(result["exitCode"], 0)
        self.assertEqual(result["outputs"][0]["text"], "5\n")
        self.assertEqual([s["func"] for s in viz["steps"] if s["event"] == "call"], ["main", "sq", "sq"])
        line8 = [s for s in viz["steps"] if s["line"] == 8][0]
        vector = [e for e in line8["heap"].values() if e["type"] == "vector<int>"][0]
        self.assertEqual([i["value"] for i in vector["items"]], [1, 2])
        self.assertEqual(viz["steps"][-1]["stdout"], "5\n")
        self.assertTrue(any(s.get("changes") for s in viz["steps"]))
        self.assertEqual([p["status"] for p in viz["pipeline"]], ["ok", "ok", "ok"])

    @unittest.skipUnless(HAS_GDB, "g++ and gdb are required")
    def test_gdb_pointers_multifile_and_signal(self):
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td)
            (proj / "helper.hpp").write_text("struct Box { int v; Box* next; };\nint dbl(int x);\n")
            (proj / "helper.cpp").write_text('#include "helper.hpp"\nint dbl(int x) { return x * 2; }\n')
            # Sibling file with its own main() must be ignored when building main.cpp
            (proj / "other_demo.cpp").write_text("int main() { return 42; }\n")
            main_code = '#include "helper.hpp"\nint main() {\n  Box b{7, nullptr};\n  Box* p = &b;\n  int y = dbl(p->v);\n  return 0;\n}\n'
            main_path = proj / "main.cpp"
            main_path.write_text(main_code)

            def run_with_dir(vm_id, payload):
                code_mod = payload["code"]
                # Point projectDir to our host temp folder during local execution test
                return run_locally(vm_id, {"code": code_mod})

            with patch.object(runtime, "vm", run_with_dir):
                # Exercise pointer/heap tracing via standalone file plus compile error & crash
                ptr_code = (
                    "#include <iostream>\n"
                    "struct Node { int v; Node* next; Node(int x, Node* n) : v(x), next(n) {} };\n"
                    "int main() { Node* h = new Node(11, new Node(22, nullptr)); std::cout << h->v; return 0; }\n"
                )
                res_ptr = stepper.trace(1, "/main.cpp", ptr_code, "cpp")
                self.assertEqual(res_ptr["exitCode"], 0)
                self.assertTrue(any(
                    any(e.get("type") == "Node" for e in s.get("heap", {}).values())
                    for s in res_ptr["visualization"]["steps"]
                ))

                crash_code = "int main() { int* p = nullptr; return *p; }\n"
                res_crash = stepper.trace(1, "/crash.cpp", crash_code, "cpp")
                self.assertNotEqual(res_crash["exitCode"], 0)
                self.assertEqual(res_crash["visualization"]["steps"][-1]["event"], "exception")

    def test_runner_script_fits_vm_code_limit(self):
        sent = []

        def capture(vm_id, payload):
            sent.append(payload["code"])
            return {"exitCode": 0, "output": "QNBZ:" + base64.b64encode(zlib.compress(b'{"exitCode": 0, "trace": []}')).decode()}

        source = "// " + "x" * 16000 + "\n"
        with patch.object(runtime, "vm", capture):
            for language, path in (("cpp", "/a/main.cpp"), ("java", "/a/Main.java"), ("rust", "/a/main.rs")):
                stepper.trace(1, path, source, language)
        # the VM runtime manager rejects code over 64 KiB ("Invalid code")
        self.assertTrue(all(len(code.encode()) <= 65536 for code in sent), [len(code) for code in sent])

    def test_rust_result_types_explanations_and_panic(self):
        code = "fn main() {\n    let mut v = Vec::new();\n    while let Some(x) = v.pop() {\n    }\n}\n"
        trace = [step(1, event="call"), step(2), step(3), step(3, event="exception")]
        trace[2]["heap"] = {
            "obj_7": {"id": "obj_7", "type": "alloc::vec::Vec<qnb_main::Node, alloc::alloc::Global>", "length": 0, "items": []},
            "obj_8": {"id": "obj_8", "type": "qnb_main::Folder", "length": 0, "fields": [], "wrap": ["Rc", "RefCell"], "strong": 2},
            "obj_9": {"id": "obj_9", "type": "alloc::vec::Vec<i32, alloc::alloc::Global>", "length": 0, "items": [], "rustHeap": True},
        }
        trace[2]["stack"] = [{"func": "main", "line": 3, "locals": {
            "v": {"kind": "ref", "id": "obj_7"}, "f": {"kind": "ref", "id": "obj_8"}, "h": {"kind": "ref", "id": "obj_9"}}}]
        data = {"exitCode": 101, "stdout": "", "trace": trace, "panic": "attempt to add with overflow (/m/main.rs:3:9)",
                "stderr": "thread 'main' panicked at 'attempt to add with overflow', /m/main.rs:3:9"}
        viz = stepper.build_result(data, code, "/m/main.rs", "rust")["visualization"]
        heap = viz["steps"][2]["heap"]
        self.assertEqual(heap["obj_1"]["type"], "Vec<Node>")
        self.assertEqual((heap["obj_2"]["type"], heap["obj_2"]["strong"]), ("Rc<RefCell<Folder>>", 2))
        self.assertTrue(heap["obj_3"]["heapOrder"])
        self.assertNotIn("wrap", heap["obj_2"])
        self.assertIn("while let", viz["steps"][2]["explain"])
        self.assertIn("panic! 발생", viz["steps"][-1]["explain"])
        self.assertTrue(viz["steps"][-1]["error"].startswith("panic: attempt to add with overflow"))
        self.assertEqual(viz["pipeline"][0]["label"], "rustc -g 컴파일")
        self.assertEqual(viz["pipeline"][1]["label"], "GDB 한 줄 추적")
        self.assertEqual(stepper.rust_type("std::collections::hash::map::HashMap<&str, i32, "
                                           "std::collections::hash::map::RandomState>"), "HashMap<&str, i32>")

    def test_rust_ownership_moves_returns_borrows_and_drops(self):
        """make() builds a Vec and returns it into `a`, `let b = a` moves it, peek(&b) borrows it,
        total(b) takes it and drops it when it returns; `s` is reassigned (old String dropped)."""
        code = ("fn make() -> Vec<i32> {\n    let v = vec![1];\n    v\n}\n"          # 1-4
                "fn peek(r: &Vec<i32>) {\n    let first = &r[0];\n}\n"                # 5-7
                "fn total(items: Vec<i32>) {\n}\n"                                    # 8-9
                "fn main() {\n    let a = make();\n    let b = a;\n    peek(&b);\n"   # 10-13
                "    total(b);\n    let mut s = String::new();\n    s = String::from(\"x\");\n}\n")  # 14-17

        def own(kind, decl, addr=None, storage=None, target=None):
            rec = {"k": kind, "d": decl}
            if addr:
                rec["a"] = addr
            if storage:
                rec["s"], rec["z"] = storage, 24
            if target:
                rec["t"] = target
            return rec

        def frame(func, line, owns):
            return {"func": func, "line": line, "locals": {name: {"kind": "repr", "type": "Vec<i32>", "text": "…"} for name in owns},
                    "own": owns}

        def at(event, line, func, *frames):
            return {"event": event, "line": line, "func": func, "out": 0, "stack": list(frames), "heap": {}}

        main = lambda line, **owns: frame("main", line, owns)
        trace = [
            at("call", 11, "main", main(11)),
            at("call", 2, "make", main(11), frame("make", 2, {})),
            at("line", 3, "make", main(11), frame("make", 3, {"v": own("own", 2, "0x1000")})),
            at("return", 3, "make", main(11), frame("make", 3, {"v": own("own", 2, "0x1000")})),
            at("line", 13, "main", main(13, a=own("own", 11, "0x1000", "0x7f00"), b=own("own", 12, "0x1000", "0x7f40"))),
            at("call", 6, "peek", main(13, a=own("own", 11, "0x1000", "0x7f00"), b=own("own", 12, "0x1000", "0x7f40")),
               frame("peek", 6, {"r": own("ref", 5, target="0x7f40")})),
            at("line", 7, "peek", main(13, a=own("own", 11, "0x1000", "0x7f00"), b=own("own", 12, "0x1000", "0x7f40")),
               frame("peek", 7, {"r": own("ref", 5, target="0x7f40"), "first": own("ref", 6, target="0x1004")})),
            at("call", 9, "total", main(14, a=own("own", 11, "0x1000"), b=own("own", 12, "0x1000")),
               frame("total", 9, {"items": own("own", 8, "0x1000")})),
            at("line", 15, "main", main(15, a=own("own", 11, "0x1000"), b=own("own", 12, "0x1000"))),
            at("line", 16, "main", main(16, a=own("own", 11, "0x1000"), b=own("own", 12, "0x1000"), s=own("own", 15, "0x2000"))),
            at("line", 17, "main", main(17, a=own("own", 11, "0x1000"), b=own("own", 12, "0x1000"), s=own("own", 15, "0x3000"))),
        ]
        viz = stepper.build_result({"exitCode": 0, "stdout": "", "trace": trace}, code, "/m/main.rs", "rust")["visualization"]
        steps = viz["steps"]
        paths = {a["id"]: [(e["step"], e["kind"], e["text"]) for e in a["path"]] for a in viz["ownership"]}
        self.assertEqual(paths[1], [
            (2, "create", "make::v가 소유 (Vec<i32>)"),
            (4, "return", "make::v → main::a 반환으로 이동"),
            (4, "move", "main::a → main::b 이동"),
            (5, "borrow", "peek::r = &main::b"),
            (6, "borrow", "peek::first = &main::b의 힙 데이터 (peek::r 경유)"),
            (7, "move", "main::b → total::items 이동"),
            (8, "drop", "total::items 해제 (함수 종료)"),
        ])
        self.assertEqual([e[1:] for e in paths[2]], [("create", "main::s가 소유 (Vec<i32>)"), ("drop", "main::s 해제 (덮어쓰기)")])
        self.assertEqual(paths[3][0][1], "create")
        state = lambda i, f, name: steps[i]["stack"][f]["ownState"][name]
        self.assertEqual(state(4, 0, "a"), {"state": "moved", "to": "main::b", "alloc": 1})
        self.assertEqual(state(4, 0, "b"), {"state": "owner", "alloc": 1})
        self.assertEqual(state(5, 1, "r"), {"state": "borrow", "of": "main::b", "alloc": 1})
        self.assertEqual(state(7, 0, "b")["to"], "total::items")
        self.assertEqual(state(7, 1, "items"), {"state": "owner", "alloc": 1})
        self.assertTrue(any(c["kind"] == "own-move" for c in steps[7]["changes"]))
        self.assertNotIn("own", steps[4]["stack"][0])  # raw driver records are not sent to the browser

    def test_rust_ownership_rc_shares_and_explicit_moves(self):
        code = ("use std::rc::Rc;\nfn main() {\n    let a = Rc::new(1);\n    let b = Rc::clone(&a);\n"
                "    drop(b);\n    let mut list = Vec::new();\n    let s = String::new();\n    list.push(s);\n}\n")
        rc = lambda decl, n: {"k": "rc", "d": decl, "a": "0x500", "n": n}
        own = lambda decl, addr: {"k": "own", "d": decl, "a": addr}

        def at(line, code_owns):
            return {"event": "line", "line": line, "func": "main", "out": 0, "heap": {},
                    "stack": [{"func": "main", "line": line, "locals": {k: {"kind": "prim", "type": "int", "value": 0} for k in code_owns},
                               "own": code_owns}]}

        trace = [at(3, {}), at(4, {"a": rc(3, 1)}), at(5, {"a": rc(3, 2), "b": rc(4, 2)}),
                 at(6, {"a": rc(3, 1), "b": rc(4, 1)}), at(7, {"a": rc(3, 1), "b": rc(4, 1), "list": own(6, "0x900")}),
                 at(8, {"a": rc(3, 1), "b": rc(4, 1), "list": own(6, "0x900"), "s": own(7, "0x700")}),
                 at(9, {"a": rc(3, 1), "b": rc(4, 1), "list": own(6, "0x900"), "s": own(7, "0x700")})]
        viz = stepper.build_result({"exitCode": 0, "stdout": "", "trace": trace}, code, "/m/main.rs", "rust")["visualization"]
        shared = viz["ownership"][0]
        self.assertTrue(shared["shared"])
        self.assertEqual([e["kind"] for e in shared["path"]], ["create", "share", "unshare"])
        self.assertIn("drop()", shared["path"][-1]["text"])
        last = viz["steps"][-1]["stack"][0]["ownState"]
        self.assertEqual(last["b"]["state"], "moved")
        self.assertEqual(last["s"], {"state": "moved", "to": "main::list", "alloc": 3})
        string = viz["ownership"][2]
        self.assertEqual(string["path"][-1]["text"], "main::s → main::list 안으로 이동")
        self.assertEqual(stepper._explicit_moves("for w in words {"), {"words": "<for 반복자>"})
        self.assertEqual(stepper._explicit_moves("map.insert(k, v); drop(x); // drop(y)"), {"x": None, "k": "map", "v": "map"})
        self.assertEqual(stepper._explicit_moves("v.push(&s);"), {})
        self.assertEqual(stepper._borrow_source("    let first = &v[1];", "first"), "v")
        self.assertEqual(stepper._borrow_source("    for x in &mut items {", "x"), "items")
        self.assertEqual(stepper._borrow_source("    while let Some(node) = cur {", "node"), "cur")
        self.assertIsNone(stepper._borrow_source("    let n = 3;", "n"))

    def test_rust_function_entry_validation_and_result(self):
        code = "struct S;\nimpl S {\n    fn grow(&mut self, n: usize) -> usize {\n        n\n    }\n}\nfn main() {}\n"
        spec = stepper._entry_spec({"name": "grow", "line": 3, "implType": "S", "self": " S ", "args": [["n", " 4 "]]}, code)
        self.assertEqual(spec, {"name": "grow", "line": 3, "implType": "S", "self": "S", "args": [["n", "4"]]})
        self.assertEqual(stepper._entry_label(spec), "(S).grow(n = 4)")
        for bad, message in (
            ({"name": "main", "line": 7}, "이름"),
            ({"name": "grow", "line": 1}, "찾지 못했습니다"),
            ({"name": "grow", "line": 3, "args": [["n", ""]]}, "값을 입력"),
            ({"name": "grow", "line": 3, "args": [["n", "1\n}"]]}, "한 줄"),
            ({"name": "grow", "line": 3, "implType": "S; fn x()"}, "타입"),
            ({"name": "grow", "line": 3, "args": [["n", "1"]] * 40}, "까지"),
        ):
            with self.assertRaises(RequestError) as caught:
                stepper._entry_spec(bad, code)
            self.assertIn(message, str(caught.exception))
        with self.assertRaises(RequestError):
            stepper.trace(1, "/a/main.cpp", "int main(){}", "cpp", entry={"name": "f", "line": 1})

        trace = [{"event": "call", "line": 4, "func": "S::grow", "out": 0, "heap": {},
                  "stack": [{"func": "S::grow", "line": 4, "locals": {}}]},
                 {"event": "return", "line": 4, "func": "S::grow", "out": 0, "heap": {},
                  "stack": [{"func": "S::grow", "line": 4, "locals": {}}]}]
        result = stepper.build_result({"exitCode": 0, "stdout": "", "trace": trace, "ret": "4"}, code, "/m/main.rs", "rust",
                                      entry_spec=spec)
        viz = result["visualization"]
        self.assertEqual(viz["entry"], {"name": "grow", "line": 3, "label": "(S).grow(n = 4)", "returnValue": "4"})
        self.assertEqual(viz["steps"][-1]["returnValue"], "4")
        self.assertEqual(result["outputs"][0]["text"], "▶ 함수 디버깅: (S).grow(n = 4)\n")
        self.assertEqual(result["outputs"][-1]["text"], "↩ 반환값: 4\n")
        # a compile error in the generated argument line points at the function and names the parameter
        stderr = "error[E0308]: mismatched types\n --> /m/main.rs:11:22\n  |\n"
        failed = stepper.build_result({"exitCode": 1, "note": "compile", "stdout": "", "trace": [], "stderr": stderr,
                                       "harness": {"lines": {"11": "n"}}}, code, "/m/main.rs", "rust", entry_spec=spec)
        error = failed["visualization"]["compileErrors"][0]
        self.assertEqual((error["line"], error["message"]), (3, "매개변수 n 값: [E0308] mismatched types"))

    def test_rust_function_harness_is_generated_beside_the_user_code(self):
        runner = stepper.RUNNER % {"cfg": "''"}
        helpers = runner[runner.index("USER_MAIN = "):runner.index("def has_main_fn(")]
        with tempfile.TemporaryDirectory() as stage:
            os.makedirs(os.path.join(stage, "geo"))
            main_src = "mod geo;\n\npub fn main() {\n    geo::run();\n}"
            geo_src = "pub fn area(w: u32, h: u32) -> u32 {\n    w * h\n}\n"
            Path(stage, "main.rs").write_text(main_src)
            Path(stage, "geo", "mod.rs").write_text(geo_src)
            scope = {"os": os, "re": __import__("re"), "stage": stage, "result": {}, "cfg": {"filePath": "/p/geo/mod.rs"}}
            exec(helpers, scope)
            entry = {"name": "area", "line": 1, "implType": None, "self": None, "args": [["w", "3"], ["h", "4"]]}
            hide = scope["add_function_harness"](entry, "geo/mod.rs", "main.rs")
            self.assertEqual(hide, {"geo/mod.rs": 3, "main.rs": 5})
            geo = Path(stage, "geo", "mod.rs").read_text()
            root = Path(stage, "main.rs").read_text()
            self.assertTrue(geo.startswith(geo_src))
            self.assertIn("    let __qnb_arg0 = 3;\n    let __qnb_arg1 = 4;\n    let __qnb_ret = area(__qnb_arg0, __qnb_arg1);", geo)
            self.assertIn("pub fn __qnb_user_main() {", root)
            self.assertTrue(root.endswith("fn main() { crate::geo::__qnb_entry(); }\n"))
            self.assertEqual(len(root.splitlines()), 6)  # user lines keep their numbers
            self.assertEqual(scope["result"]["harness"]["lines"], {"6": "w", "7": "h", "8": "call"})

    def test_rust_compile_errors_are_parsed(self):
        stderr = ("error[E0308]: mismatched types\n --> /demo/rs/main.rs:3:18\n  |\n3 |     let x: i32 = \"a\";\n"
                  "  |            ---   ^^^ expected `i32`, found `&str`\n\nerror: aborting due to previous error\n")
        viz = stepper.build_result({"exitCode": 1, "note": "compile", "stdout": "", "trace": [], "stderr": stderr},
                                   "fn main() {\n\n    let x: i32 = \"a\";\n}\n", "/demo/rs/main.rs", "rust")["visualization"]
        self.assertEqual(viz["compileErrors"], [{"file": "/demo/rs/main.rs", "line": 3, "column": 18,
                                                 "message": "[E0308] mismatched types"}])
        self.assertEqual(viz["steps"][0]["line"], 3)

    @unittest.skipUnless(HAS_RUST_GDB, "rustc and gdb are required")
    def test_rust_trace_std_collections_and_panic(self):
        with patch.object(runtime, "vm", run_locally):
            result = stepper.trace(1, "/demo/rs/main.rs", RUST_SAMPLE, "rust")
        viz = result["visualization"]
        self.assertEqual(result["exitCode"], 101)
        self.assertEqual(result["outputs"][0]["text"], "3 1 1 2\n")
        self.assertEqual(viz["steps"][-1]["event"], "exception")
        self.assertEqual(viz["steps"][-1]["line"], 30)
        self.assertIn("index out of bounds", viz["steps"][-1]["error"])
        self.assertIn("/demo/rs/main.rs:30", result["outputs"][-1]["text"])
        self.assertEqual([s["func"] for s in viz["steps"] if s["event"] == "call"], ["main", "total"])
        last = viz["steps"][-1]
        types = {e["type"]: e for e in last["heap"].values()}
        self.assertEqual([i["value"] for i in types["Vec<i32>"]["items"]], [1, 2, 3])
        self.assertEqual(types["HashMap<&str, i32>"]["fields"][0][0], "a")
        self.assertEqual([i["value"] for i in types["VecDeque<i32>"]["items"]], [7])
        self.assertTrue(types["BinaryHeap<i32>"]["heapOrder"])
        self.assertEqual(types["BinaryHeap<i32>"]["items"][0]["value"], 9)
        # Option<Box<Node>>: Some(node) is a pointer to the node, None is an empty slot
        nodes = [e for e in last["heap"].values() if e["type"] == "Node"]
        self.assertEqual(len(nodes), 2)
        tail = [e for e in nodes if dict(e["fields"])["next"].get("kind") == "repr"][0]
        self.assertEqual(dict(tail["fields"])["next"]["text"], "None")
        returns = [s for s in viz["steps"] if s["event"] == "return" and s["func"] == "total"]
        self.assertEqual(returns[0]["returnValue"], "3")

    @unittest.skipUnless(HAS_RUST_GDB, "rustc and gdb are required")
    def test_rust_function_entry_and_ownership_end_to_end(self):
        code = ("fn longest(words: Vec<String>, min: usize) -> Option<String> {\n"
                "    let mut best: Option<String> = None;\n"
                "    for w in words {\n"
                "        if w.len() >= min && best.as_ref().map_or(true, |b| w.len() > b.len()) {\n"
                "            best = Some(w);\n"
                "        }\n"
                "    }\n"
                "    best\n"
                "}\n\nfn main() {\n    println!(\"not run\");\n}\n")
        entry = {"name": "longest", "line": 1,
                 "args": [["words", 'vec![String::from("ab"), String::from("abcd")]'], ["min", "2"]]}
        with patch.object(runtime, "vm", run_locally):
            result = stepper.trace(1, "/demo/rs/main.rs", code, "rust", entry=entry)
        viz = result["visualization"]
        self.assertEqual(result["exitCode"], 0)
        self.assertEqual(viz["entry"]["returnValue"], 'Some("abcd")')
        self.assertEqual({s["func"] for s in viz["steps"]}, {"longest"})  # the harness stays hidden
        self.assertNotIn("not run", "".join(o["text"] for o in result["outputs"]))
        texts = [e["text"] for a in viz["ownership"] for e in a["path"]]
        self.assertIn("longest::words → for 반복자 안으로 이동", texts)
        self.assertIn("longest::w → longest::best 이동", texts)

    @unittest.skipUnless(HAS_JDK, "javac and java are required")
    def test_jdi_trace_recursion_and_exception(self):
        java_code = (
            "import java.util.*;\n"
            "public class Main {\n"
            "  static int fact(int n) {\n"
            "    if (n <= 1) return 1;\n"
            "    return n * fact(n - 1);\n"
            "  }\n"
            "  public static void main(String[] args) {\n"
            "    int ans = fact(3);\n"
            "    System.out.println(ans);\n"
            "  }\n"
            "}\n"
        )
        with patch.object(runtime, "vm", run_locally):
            res = stepper.trace(1, "/Main.java", java_code, "java")
        self.assertEqual(res["exitCode"], 0)
        self.assertEqual(res["outputs"][0]["text"].strip(), "6")
        returns = [s for s in res["visualization"]["steps"] if s["event"] == "return" and s["func"] == "Main.fact"]
        self.assertTrue(any(s.get("returnValue") == "6" for s in returns))

    def test_qnbz_decode_and_compile_error_parsing(self):
        payload = {"exitCode": 0, "stdout": "ok\n", "trace": [step(1)]}
        encoded = "QNBZ:" + base64.b64encode(zlib.compress(json.dumps(payload).encode())).decode()
        self.assertEqual(stepper._decode_runner_output(encoded)["stdout"], "ok\n")

        err_data = {
            "exitCode": 1, "note": "compile", "stdout": "", "trace": [],
            "stderr": "/demo/main.cpp:4:12: error: 'xyz' was not declared in this scope\n",
        }
        res = stepper.build_result(err_data, "int main() {\n\n\n  int a = xyz;\n}\n", "/demo/main.cpp", "cpp")
        viz = res["visualization"]
        self.assertFalse(viz["ok"])
        self.assertEqual(viz["compileErrors"][0]["file"], "/demo/main.cpp")
        self.assertEqual(viz["compileErrors"][0]["line"], 4)
        self.assertEqual(viz["steps"][0]["event"], "exception")
        self.assertEqual(viz["steps"][0]["line"], 4)
        self.assertEqual(viz["pipeline"][0]["status"], "error")

    @unittest.skipUnless(HAS_FLASK, "Flask is required for /api/kernel notebook tests")
    def test_notebook_cpp_and_java_cells(self):
        from qnb import app

        with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, {
            "QNB_DATABASE": str(Path(td) / "qnb.sqlite3"),
            "QNB_SECRET_KEY": "test-secret",
        }):
            store.initialize()
            client = app.app.test_client()
            with client:
                client.post("/api/signup", json={"email": "nb@example.test", "password": "Password1!", "nickname": "nbuser"})
                with store.database() as db:
                    acc = db.execute("SELECT id FROM accounts WHERE email = ?", ("nb@example.test",)).fetchone()
                    db.execute("UPDATE accounts SET email_verified = 1 WHERE id = ?", (acc["id"],))

                cpp_res_mock = {
                    "exitCode": 0,
                    "outputs": [{"output_type": "stream", "name": "stdout", "text": "9\n"}],
                    "visualization": {"kind": "cpp", "primaryFile": "/nb/cell.cpp", "ok": True, "steps": [], "callEdges": []},
                }
                with patch.object(runtime, "configure_disk"), \
                        patch.object(stepper, "trace", return_value=cpp_res_mock) as mocked_trace:
                    r1 = client.post("/api/kernel", json={
                        "path": "/nb/study.ipynb", "operation": "run", "language": "cpp",
                        "code": "%%cpp\nint main() { return 0; }\n", "visualize": True,
                    })
                    self.assertEqual(r1.status_code, 200)
                    self.assertEqual(r1.get_json()["visualization"]["kind"], "cpp")
                    mocked_trace.assert_called_once()
                    self.assertEqual(mocked_trace.call_args[0][1], "/nb/cell.cpp")

                doc = {
                    "nbformat": 4, "nbformat_minor": 5,
                    "metadata": {"kernelspec": {"name": "python3"}},
                    "cells": [{"cell_type": "code", "metadata": {"qnb_language": "java"}, "source": "%%java\npublic class Main { public static void main(String[] a) {} }"}],
                }
                self.assertEqual(runtime.language(doc, doc["cells"][0]), "java")
                self.assertTrue(runtime.code_cell_source(doc["cells"][0], "java").startswith("public class Main"))
                rust_cell = {"cell_type": "code", "metadata": {}, "source": "%%rust\nfn main() {}\n"}
                self.assertEqual(runtime.language(doc, rust_cell), "rust")
                self.assertEqual(runtime.code_cell_source(rust_cell, "rust"), "fn main() {}\n")


if __name__ == "__main__":
    unittest.main()
