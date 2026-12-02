"""Graph edits of .orch sources, MCP tool registration and the editor's HTTP endpoints."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from qnb import collab, mcp_server, orchtools, store
from qnb.runtime import RequestError

try:
    from tests.test_collab_and_mcp import FakeVMFilesystem
except ImportError:  # run from inside tests/
    from test_collab_and_mcp import FakeVMFilesystem

try:
    from tests.test_orchestration import SUPPORT
except ImportError:
    from test_orchestration import SUPPORT

BRIEF = "\n".join([
    "# 헤더 주석은 그대로 남습니다",
    "orchestration Brief",
    "  input dir : text",
    "  tool ls = qnb_list_files(path = input)",
    '  prompt sum = "목록을 요약한다"',
    "  output out : markdown",
    "",
    "  flow brief",
    "    dir -> ls -> sum -> out",
    "",
    "orchestration Other",
    '  prompt x = "그대로"',
    "",
])


def edit(src, name, *ops):
    return orchtools.edit_source(src, name, list(ops))


class EditSourceTests(unittest.TestCase):
    def test_add_nodes_and_edges_keeps_the_rest_of_the_file(self):
        src, o, notes = edit(BRIEF, "Brief",
                             {"op": "add_node", "kind": "route", "name": "size", "prompt": "길이", "ports": ["short", "long"]},
                             {"op": "add_node", "kind": "prompt", "name": "cut", "prompt": "줄인다"},
                             {"op": "add_edge", "flow": "brief", "edge": "sum -> size"},
                             {"op": "add_edge", "flow": "brief", "from": "size", "port": "long", "to": "cut"},
                             {"op": "add_edge", "flow": "brief", "edge": "cut -> out"},
                             {"op": "add_edge", "flow": "brief", "edge": "size.short -> out"},
                             {"op": "remove_edge", "flow": "brief", "edge": "sum -> out"})
        self.assertTrue(src.startswith("# 헤더 주석은 그대로 남습니다\norchestration Brief\n"))
        self.assertIn('  route size = "길이" -> short, long', src)
        self.assertIn("    size.long -> cut", src)
        self.assertIn('\norchestration Other\n  prompt x = "그대로"\n', src)
        self.assertEqual(set(o.flows["brief"].edges), {
            ("dir", None, "ls"), ("ls", None, "sum"), ("sum", None, "size"),
            ("size", "long", "cut"), ("cut", None, "out"), ("size", "short", "out")})
        self.assertEqual(len(notes), 7)

    def test_a_new_block_and_a_new_flow_are_created_on_demand(self):
        src, o, _ = edit("", "Fresh",
                         {"op": "add_node", "kind": "input", "name": "q", "media": "text"},
                         {"op": "add_node", "kind": "prompt", "name": "a", "prompt": "답"},
                         {"op": "add_edge", "flow": "ask", "edge": "q -> a"})
        self.assertEqual(src, 'orchestration Fresh\n  input q : text\n  prompt a = "답"\n\n  flow ask\n    q -> a\n')

    def test_invalid_results_change_nothing(self):
        for ops, needle in [
            ([{"op": "add_edge", "flow": "brief", "edge": "out -> dir"}], "입력"),
            ([{"op": "add_edge", "flow": "brief", "edge": "sum -> ls"}], "순환"),
            ([{"op": "add_edge", "flow": "brief", "edge": "ls.yes -> sum"}], "출구"),
            ([{"op": "add_node", "kind": "prompt", "name": "ls", "prompt": "x"}], "이미 쓰인"),
            ([{"op": "add_node", "kind": "function", "name": "f"}], "python"),
            ([{"op": "add_node", "kind": "route", "name": "r", "prompt": "x", "ports": ["one"]}], "출구"),
            ([{"op": "add_node", "kind": "nope", "name": "r"}], "노드 종류"),
            ([{"op": "remove_edge", "flow": "brief", "edge": "dir -> sum"}], "없습니다"),
        ]:
            with self.assertRaises(RequestError) as ctx:
                edit(BRIEF, "Brief", *ops)
            self.assertIn(needle, str(ctx.exception), ops)

    def test_rename_follows_edges_groups_and_layout(self):
        src, o, _ = edit(SUPPORT, "Support",
                         {"op": "set_layout", "positions": {"sign": [10, 20], "show": [300, 20]}},
                         {"op": "rename", "name": "pitch", "new_name": "reply"},
                         {"op": "rename", "name": "sign", "new_name": "stamp"},
                         {"op": "rename", "name": "handle", "new_name": "support"})
        self.assertIn('  group Careful { diagnose, reply } = "단정 금지"', src)
        self.assertIn(("log", None, "reply"), o.flows["support"].edges)
        self.assertIn("    reply -> stamp", src)
        self.assertIn("  flow support", src)
        self.assertEqual(o.layout["stamp"], [10.0, 20.0])
        self.assertIn("  layout stamp 10 20, show 300 20", src)
        self.assertIn("  # 그룹", src)

    def test_remove_node_cascades(self):
        src, o, notes = edit(SUPPORT, "Support", {"op": "remove_node", "name": "pitch"})
        self.assertNotIn("pitch", src)
        self.assertIn("  group Careful { diagnose }", src)
        self.assertNotIn(("research", None, "pitch"), o.flows["handle"].edges)
        src, o, notes = edit(BRIEF, "Brief", {"op": "remove_node", "name": "ls"}, {"op": "remove_node", "name": "dir"},
                             {"op": "remove_edge", "flow": "brief", "edge": "sum -> out"})
        self.assertNotIn("flow brief", src)

    def test_update_node_changes_kind_and_drops_edges_that_no_longer_fit(self):
        src, o, notes = edit(SUPPORT, "Support", {"op": "update_node", "name": "triage", "kind": "prompt", "prompt": "요약"})
        self.assertIn('  prompt triage = "요약"', src)
        self.assertFalse(any(p for _, p, _ in o.flows["handle"].edges))
        self.assertIn("    triage -> diagnose, research, log", src)
        src, o, _ = edit(SUPPORT, "Support", {"op": "update_node", "name": "triage", "python": "agents/t.py:pick"})
        self.assertIn("  route triage = python agents/t.py:pick -> bug, idea", src)
        src, o, _ = edit(SUPPORT, "Support", {"op": "update_node", "name": "triage", "ports": ["bug", "idea", "spam"]})
        self.assertEqual(o.nodes["triage"].ports, ["bug", "idea", "spam"])
        src, o, _ = edit(SUPPORT, "Support", {"op": "update_node", "name": "ticket", "media": "image", "file": "/a.png"})
        self.assertIn('  input ticket : image = file "/a.png"', src)

    def test_groups_and_caches(self):
        src, o, _ = edit(SUPPORT, "Support",
                         {"op": "add_group", "name": "Fast", "members": ["research", "log"]},
                         {"op": "update_group", "name": "Careful", "preprompt": "출처를 밝혀라", "members": ["pitch"]},
                         {"op": "add_cache", "name": "style", "text": "존댓말"},
                         {"op": "remove_cache", "name": "tone"})
        self.assertIn("  group Fast { research, log }", src)
        self.assertIn('  group Careful { pitch } = "출처를 밝혀라"', src)
        self.assertIn('  cache style = "존댓말"', src)
        self.assertNotIn("tone", src)
        src, o, _ = edit(src, "Support", {"op": "remove_group", "name": "Fast"})
        self.assertNotIn("Fast", src)

    def test_a_block_with_errors_must_be_fixed_in_the_file_first(self):
        broken = BRIEF.replace("    dir -> ls -> sum -> out", "    dir -> ghost")
        with self.assertRaisesRegex(RequestError, "먼저 파일에서"):
            edit(broken, "Brief", {"op": "add_node", "kind": "prompt", "name": "z", "prompt": "x"})


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        collab.staging.reset_for_tests()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"QNB_DATABASE": str(Path(self.tmpdir.name) / "qnb.sqlite3")})
        self.env.start()
        store.initialize()
        with store.database() as db:
            db.execute("INSERT INTO accounts (id, email, password, vm_id) VALUES (1, 'a@example.test', 'pw', 1900000000)")
        self.workspace = {"owner_id": 1, "owner_email": "a@example.test", "vm_id": 1900000000, "shared": False}
        self.actor = {"accountId": 1, "email": "a@example.test", "nickname": "a", "kind": "mcp"}
        self.fs = FakeVMFilesystem({"/brief.orch": BRIEF})
        self.patches = [patch("qnb.runtime.workspace", side_effect=self.fs.workspace),
                        patch("qnb.runtime.configure_disk", lambda vm_id: None)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        collab.staging.reset_for_tests()
        self.env.stop()
        self.tmpdir.cleanup()

    def rpc(self, method, params=None):
        resp, _ = mcp_server.handle_jsonrpc_payload({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
                                                    self.workspace, self.actor, mcp_session_id="cli")
        return resp["result"]

    def call(self, name, args):
        res = self.rpc("tools/call", {"name": name, "arguments": args})
        text = res["content"][0]["text"]
        try:
            return json.loads(text), res["isError"]
        except json.JSONDecodeError:
            return text, res["isError"]

    def tools(self):
        return {t["name"]: t for t in self.rpc("tools/list")["tools"]}

    def test_flows_become_tools_and_edits_update_them(self):
        self.assertNotIn("orch_Brief_brief", self.tools())
        out, err = self.call("qnb_orchestrations", {"path": "/brief.orch"})
        self.assertFalse(err, out)
        self.assertEqual({t["tool"] for t in out["tools"]}, {"orch_Brief_brief"})
        tool = self.tools()["orch_Brief_brief"]
        self.assertIn("★prompt sum", tool["description"])
        self.assertEqual(tool["inputSchema"]["required"], ["inputs"])

        out, err = self.call("qnb_orchestration_edit", {"path": "/brief.orch", "orchestration": "Brief", "operations": [
            {"op": "add_node", "kind": "function", "name": "fmt", "python": "agents/f.py:fmt"},
            {"op": "add_edge", "flow": "short", "edge": "dir -> fmt"}]})
        self.assertFalse(err, out)
        self.assertIn("    dir -> fmt", self.fs.files["/brief.orch"]["text"])
        self.assertTrue({"orch_Brief_brief", "orch_Brief_short", "orch_Brief_fmt"} <= set(self.tools()))

        out, err = self.call("qnb_orchestration_edit", {"path": "/brief.orch", "orchestration": "Brief", "operations": [
            {"op": "remove_flow", "name": "short"}]})
        self.assertNotIn("orch_Brief_short", self.tools())

        out, err = self.call("qnb_orchestration_edit", {"path": "/notes.cat", "orchestration": "Brief",
                                                        "operations": [{"op": "remove_flow", "name": "brief"}]})
        self.assertTrue(err)

    def test_a_broken_block_keeps_its_last_good_tools(self):
        self.call("qnb_orchestrations", {"path": "/brief.orch"})
        broken = BRIEF.replace("    dir -> ls -> sum -> out", "    dir -> ghost")
        synced = orchtools.sync_file(1, "/brief.orch", broken)
        self.assertEqual(synced["errors"][0]["orchestration"], "Brief")
        self.assertIn("orch_Brief_brief", self.tools())
        orchtools.sync_file(1, "/brief.orch", "")
        self.assertNotIn("orch_Brief_brief", self.tools())


class EndpointTests(unittest.TestCase):
    def test_parse_and_edit_endpoints(self):
        from qnb.app import app

        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            "QNB_DATABASE": str(Path(directory) / "qnb.sqlite3"),
        }):
            store.initialize()
            client = app.test_client()
            self.assertEqual(client.post("/api/signup", json={
                "email": "o@example.test", "password": "password123", "nickname": "o"}).status_code, 200)
            with store.database() as db:
                db.execute("UPDATE accounts SET email_verified = 1")
            res = client.post("/api/orchestration/parse", json={"source": SUPPORT})
            self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
            data = res.get_json()
            self.assertEqual(data["errors"], [])
            self.assertEqual(data["orchestrations"][0]["name"], "Support")
            self.assertNotIn("tools", data)

            res = client.post("/api/orchestration/edit", json={"source": SUPPORT, "orchestration": "Support", "operations": [
                {"op": "add_edge", "flow": "handle", "edge": "diagnose -> show"}]})
            self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
            self.assertIn("    diagnose -> sign, show", res.get_json()["source"])

            res = client.post("/api/orchestration/edit", json={"source": SUPPORT, "orchestration": "Support", "operations": [
                {"op": "add_edge", "flow": "handle", "edge": "show -> ticket"}]})
            self.assertGreaterEqual(res.status_code, 400)

            res = client.post("/api/orchestration/parse", json={"source": "x" * (300 * 1024)})
            self.assertGreaterEqual(res.status_code, 400)


if __name__ == "__main__":
    unittest.main()
