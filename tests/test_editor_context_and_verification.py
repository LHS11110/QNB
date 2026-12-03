import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from qnb import collab, editorctx, mcp_server, store, verification
from qnb.runtime import RequestError

ALICE = {"accountId": 1, "email": "alice@example.test", "nickname": "alice", "kind": "mcp"}
BOB = {"accountId": 2, "email": "bob@example.test", "nickname": "bob", "kind": "mcp"}
WORKSPACE = {"owner_id": 1, "owner_email": "alice@example.test", "vm_id": 1900000000, "shared": True}


def rpc(method, params, actor, sid, req_id=1):
    resp, _ = mcp_server.handle_jsonrpc({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params},
                                        WORKSPACE, actor, mcp_session_id=sid)
    return resp


def tool(name, args, actor, sid):
    result = rpc("tools/call", {"name": name, "arguments": args}, actor, sid)["result"]
    text = result["content"][0]["text"]
    return (json.loads(text) if not result["isError"] else text), result["isError"]


class Database(unittest.TestCase):
    def setUp(self):
        collab.staging.reset_for_tests()
        editorctx.hub.reset_for_tests()
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"QNB_DATABASE": str(Path(self.tmp.name) / "qnb.sqlite3")})
        self.env.start()
        store.initialize()
        with store.database() as db:
            db.executemany("INSERT INTO accounts (id, email, password, vm_id) VALUES (?, ?, 'pw', ?)",
                           [(1, "alice@example.test", 1900000000), (2, "bob@example.test", 1900000001)])

    def tearDown(self):
        for sid in list(mcp_server.hub._sessions):
            mcp_server.hub.close_session(sid)
        collab.staging.reset_for_tests()
        editorctx.hub.reset_for_tests()
        self.env.stop()
        self.tmp.cleanup()


class EditorContextTests(Database):
    CONTEXT = {
        "path": "/src/main.py", "language": "python", "cursor": {"line": 3, "column": 5},
        "currentLine": "    return x + 1", "lineCount": 10, "focused": True,
        "selections": [{"from": {"line": 2, "column": 1}, "to": {"line": 3, "column": 9}, "text": "def f(x):\n    return"}],
        "visible": {"fromLine": 1, "toLine": 10, "text": "def f(x):\n    return x + 1"},
        "openFiles": ["/src/main.py", "/Proofs.lean"], "columns": [],
        "junk": "dropped",
    }

    def test_snapshot_keeps_known_fields_and_is_per_account(self):
        editorctx.hub.update(1, "tab-a", WORKSPACE, self.CONTEXT)
        snap = editorctx.hub.snapshot(1)
        active = snap["active"]
        self.assertEqual((active["path"], active["name"], active["cursor"]), ("/src/main.py", "main.py", {"line": 3, "column": 5}))
        self.assertEqual(active["selections"][0]["text"], "def f(x):\n    return")
        self.assertEqual([f["name"] for f in active["openFiles"]], ["main.py", "Proofs.lean"])
        self.assertTrue(active["openFiles"][0]["active"])
        self.assertNotIn("junk", active)
        # Bob's agents see nothing of Alice's editor
        self.assertFalse(editorctx.hub.snapshot(2)["connected"])
        self.assertIsNone(editorctx.hub.snapshot(2)["active"])

    def test_most_recently_focused_tab_is_active_and_disconnect_forgets_it(self):
        editorctx.hub.update(1, "tab-a", WORKSPACE, self.CONTEXT)
        editorctx.hub.update(1, "tab-b", WORKSPACE, dict(self.CONTEXT, path="/b.rs", focused=True))
        editorctx.hub.update(1, "tab-a", WORKSPACE, dict(self.CONTEXT, focused=False, cursor={"line": 9, "column": 1}))
        self.assertEqual(editorctx.hub.snapshot(1)["active"]["path"], "/b.rs")
        editorctx.hub.remove_session(1, "tab-b")
        self.assertEqual(editorctx.hub.snapshot(1)["active"]["cursor"]["line"], 9)

    def test_malformed_input_is_bounded(self):
        ctx = editorctx.sanitize({"path": 5, "cursor": {"line": -1}, "selections": "x",
                                  "visible": {"fromLine": "a"}, "openFiles": [1, None, "/ok"],
                                  "currentLine": "x" * 10000})
        self.assertIsNone(ctx["path"])
        self.assertIsNone(ctx["cursor"])
        self.assertEqual(ctx["selections"], [])
        self.assertIsNone(ctx["visible"])
        self.assertEqual([f["path"] for f in ctx["openFiles"]], ["/ok"])
        self.assertEqual(len(ctx["currentLine"]), editorctx.MAX_LINE)

    def test_wait_returns_on_change(self):
        version = editorctx.hub.version(1)
        threading.Timer(0.05, lambda: editorctx.hub.update(1, "tab-a", WORKSPACE, self.CONTEXT)).start()
        started = time.monotonic()
        self.assertGreater(editorctx.hub.wait(1, version, 5), version)
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(editorctx.hub.wait(1, editorctx.hub.version(1), 0.01), editorctx.hub.version(1))

    def test_mcp_tools_resource_and_subscription_notifications(self):
        init = rpc("initialize", {"protocolVersion": "2025-03-26"}, ALICE, "mcp-a")["result"]
        self.assertTrue(init["capabilities"]["resources"]["subscribe"])
        names = {t["name"] for t in rpc("tools/list", {}, ALICE, "mcp-a")["result"]["tools"]}
        self.assertTrue({"qnb_editor_context", "qnb_editor_wait_for_change", "qnb_verify_function"} <= names)
        self.assertEqual(rpc("resources/list", {}, ALICE, "mcp-a")["result"]["resources"][0]["uri"], editorctx.RESOURCE_URI)

        q_alice = mcp_server.hub.attach_sse("mcp-a", WORKSPACE, ALICE)
        q_bob = mcp_server.hub.attach_sse("mcp-b", WORKSPACE, BOB)
        rpc("resources/subscribe", {"uri": editorctx.RESOURCE_URI}, ALICE, "mcp-a")
        rpc("resources/subscribe", {"uri": editorctx.RESOURCE_URI}, BOB, "mcp-b")

        editorctx.hub.update(1, "tab-a", WORKSPACE, self.CONTEXT)
        note = q_alice.get(timeout=1)
        self.assertEqual(note["method"], "notifications/resources/updated")
        self.assertEqual(note["params"]["uri"], editorctx.RESOURCE_URI)
        self.assertTrue(q_bob.empty())  # Bob is subscribed but this is Alice's editor

        read = rpc("resources/read", {"uri": editorctx.RESOURCE_URI}, ALICE, "mcp-a")["result"]["contents"][0]
        self.assertEqual(json.loads(read["text"])["active"]["currentLine"], "    return x + 1")

        snap, err = tool("qnb_editor_context", {"include_visible": False}, ALICE, "mcp-a")
        self.assertFalse(err)
        self.assertNotIn("visible", snap["active"])
        self.assertTrue(snap["active"]["sameWorkspace"])
        snap, _ = tool("qnb_editor_context", {}, BOB, "mcp-b")
        self.assertFalse(snap["connected"])

        rpc("resources/unsubscribe", {"uri": editorctx.RESOURCE_URI}, ALICE, "mcp-a")
        editorctx.hub.update(1, "tab-a", WORKSPACE, dict(self.CONTEXT, cursor={"line": 4, "column": 1}))
        self.assertTrue(q_alice.empty())

        threading.Timer(0.05, lambda: editorctx.hub.update(1, "tab-a", WORKSPACE, self.CONTEXT)).start()
        waited, _ = tool("qnb_editor_wait_for_change", {"since_version": snap["version"] + 2, "timeout_seconds": 5}, ALICE, "mcp-a")
        self.assertTrue(waited["changed"])
        self.assertEqual(waited["active"]["cursor"]["line"], 3)


PY = '''import math

class Shape:
    def area(self, r: int) -> int:
        return r * r

def add(a: int, b: int) -> int:
    return a + b

def add(a: int) -> int:
    return a
'''

LEAN = '''def add (a b : Nat) : Nat := a + b
theorem add_comm_spec (a b : Nat) : add a b = add b a := by
  unfold add; omega
'''


def fake_check(accepted=("add_comm_spec",), code=0, definitions=("add",)):
    def check_lean(vm_id, path, text, *_args):
        rows = [{"name": n} for n in accepted]
        return code, "", rows, list(accepted), [{"name": n} for n in definitions], [], []
    return check_lean


class VerificationTests(Database):
    def setUp(self):
        super().setUp()
        self.files = {"/src/geo.py": PY, "/Proofs.lean": LEAN}
        self.read = lambda path: self.files[path] if path in self.files else (_ for _ in ()).throw(RequestError("없음", 404))
        self.patches = [patch("qnb.runtime.configure_disk"), patch("qnb.runtime.check_lean", side_effect=fake_check())]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        super().tearDown()

    def status(self, recheck=None):
        result = verification.status(1, "/src/geo.py", self.files["/src/geo.py"], None, self.read, recheck=recheck)
        return {f["key"]: f for f in result["functions"]}

    def test_function_keys_are_qualified_and_overloads_distinct(self):
        keys = [f["key"] for f in verification.functions_in(PY, "python", "/a.py")]
        self.assertEqual(keys, ["Shape.area(int)", "add(int,int)", "add(int)"])
        rust = verification.functions_in("#[inline]\nfn f(x: i32) -> i32 { x }\n", None, "/a.rs")
        self.assertEqual((rust[0]["key"], rust[0]["line"]), ("f(i32)", 2))

    def test_verify_binds_one_to_one_and_status_tracks_changes(self):
        self.assertEqual(self.status()["add(int,int)"]["state"], "unbound")
        res = verification.verify(1, 1900000000, 1, "/src/geo.py", "add(int,int)", "/Proofs.lean", "add_comm_spec", self.read)
        self.assertTrue(res["verified"])
        st = self.status()["add(int,int)"]
        self.assertEqual((st["state"], st["verified"], st["lean"]["decl"]), ("verified", True, "add_comm_spec"))
        self.assertFalse(self.status()["add(int)"]["verified"])

        # the same theorem cannot verify a second function
        with self.assertRaises(RequestError) as caught:
            verification.verify(1, 1900000000, 1, "/src/geo.py", "add(int)", "/Proofs.lean", "add_comm_spec", self.read)
        self.assertEqual(caught.exception.status, 409)

        # editing an unrelated function keeps the check, editing this one invalidates it
        self.files["/src/geo.py"] = PY.replace("return r * r", "return r * r * 1")
        self.assertTrue(self.status()["add(int,int)"]["verified"])
        self.files["/src/geo.py"] = PY.replace("return a + b", "return b + a")
        self.assertEqual(self.status()["add(int,int)"]["state"], "stale-code")
        self.files["/src/geo.py"] = PY

        # a changed Lean file is re-checked before the check counts again
        self.files["/Proofs.lean"] = LEAN + "\n-- more\n"
        rechecks = []
        self.assertEqual(self.status(recheck=lambda row, text: rechecks.append(row["leanDecl"]))["add(int,int)"]["state"], "stale-lean")
        self.assertEqual(rechecks, ["add_comm_spec"])

        verification.unbind(1, "/src/geo.py", "add(int,int)")
        self.assertEqual(self.status()["add(int,int)"]["state"], "unbound")
        # released: now the other function may use it
        self.assertTrue(verification.verify(1, 1900000000, 1, "/src/geo.py", "add(int)", "/Proofs.lean", "add_comm_spec", self.read)["verified"])

    def test_failing_sorry_or_definition_is_not_verified(self):
        with patch("qnb.runtime.check_lean", side_effect=fake_check(accepted=())):  # e.g. proved with sorry
            res = verification.verify(1, 1, 1, "/src/geo.py", "Shape.area", "/Proofs.lean", "add_comm_spec", self.read)
        self.assertFalse(res["verified"])
        self.assertEqual(self.status()["Shape.area(int)"]["state"], "failed")
        with patch("qnb.runtime.check_lean", side_effect=fake_check(accepted=())):
            res = verification.verify(1, 1, 1, "/src/geo.py", "Shape.area", "/Proofs.lean", "add", self.read)
        self.assertIn("정의", res["message"])
        with patch("qnb.runtime.check_lean", side_effect=fake_check(code=1)):
            self.assertFalse(verification.verify(1, 1, 1, "/src/geo.py", "area", "/Proofs.lean", "add_comm_spec", self.read)["verified"])

    def test_rejects_bad_targets(self):
        with self.assertRaises(RequestError):
            verification.verify(1, 1, 1, "/src/geo.py", "add(int,int)", "/Proofs.txt", "t", self.read)
        with self.assertRaises(RequestError):
            verification.verify(1, 1, 1, "/src/geo.py", "add(int,int)", "/Proofs.lean", "bad name!", self.read)
        with self.assertRaises(RequestError) as caught:
            verification.verify(1, 1, 1, "/src/geo.py", "add", "/Proofs.lean", "add_comm_spec", self.read)
        self.assertEqual(caught.exception.status, 409)  # two overloads named add
        with self.assertRaises(RequestError):
            verification.verify(1, 1, 1, "/src/geo.py", "nope", "/Proofs.lean", "add_comm_spec", self.read)

    def test_mcp_verify_tool_broadcasts_to_ides(self):
        with patch("qnb.mcp_server._reader", return_value=self.read), \
                patch("qnb.channels.manager._broadcast") as broadcast:
            res, err = tool("qnb_verify_function", {"path": "/src/geo.py", "function": "add(int,int)",
                                                    "lean_path": "/Proofs.lean", "lean_decl": "add_comm_spec"}, ALICE, "mcp-a")
            self.assertFalse(err)
            self.assertTrue(res["verified"])
            broadcast.assert_called_with(1, {"type": "verification", "path": "/src/geo.py"})
            listed, _ = tool("qnb_function_verifications", {"path": "/src/geo.py"}, ALICE, "mcp-a")
            self.assertEqual([f["state"] for f in listed["functions"]], ["unbound", "verified", "unbound"])


if __name__ == "__main__":
    unittest.main()
