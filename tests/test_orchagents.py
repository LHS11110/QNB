"""The CLI agent walks a .orch graph through MCP: QNB hands out steps and never calls a model."""
import base64
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from qnb import collab, mcp_server, store

try:
    from tests.test_collab_and_mcp import FakeVMFilesystem
except ImportError:
    from test_collab_and_mcp import FakeVMFilesystem

SUPPORT = "\n".join([
    "orchestration Support",
    '  cache manual = "QNB는 증명 작업 공간이다."',
    "  start ticket",
    '  route triage = "버그 신고인지 기능 제안인지 고른다" -> bug, idea',
    '  prompt diagnose = "스크린샷과 함께 원인을 진단한다"',
    '  prompt research = "비슷한 기능 사례를 찾는다"',
    '  database log = "제안을 ideas 테이블에 저장하고 비슷한 제안 수를 센다"',
    '  prompt pitch = "조사와 기록을 바탕으로 답한다"',
    "  function stamp = python agents/stamp.py:stamp",
    '  mux pick = "두 답 중 나은 쪽을 고른다" -> keep, rewrite',
    '  group Careful { diagnose, pitch } = "근거를 들어 한국어로 답하라"',
    '  prompt finish = "최종 답변"',
    "  group Viz { stamp }",
    "",
    "  flow handle",
    "    ticket -> triage",
    "    triage.bug -> diagnose",
    "    triage.idea -> research, log",
    "    research, log -> pitch",
    "    diagnose, pitch -> stamp",
    "",
    "  flow both",
    "    ticket -> diagnose, research, log",
    "    research, log -> pitch",
    "    diagnose, pitch -> pick",
    "    pick.keep, pick.rewrite -> finish",
    "",
])

FUNCTIONS = {"stamp": lambda v: f"{v} ✓"}


def fake_vm(vm_id, payload):
    """Run a function node's code the way the VM would, with FUNCTIONS standing in for the file."""
    code = payload["code"]
    fn = re.search(r"getattr\(_m, '(\w+)'\)", code).group(1)
    value = json.loads(base64.b64decode(re.search(r"b64decode\('([A-Za-z0-9+/=]+)'\)", code).group(1)))
    out = base64.b64encode(json.dumps(FUNCTIONS[fn](value)).encode()).decode()
    return {"exitCode": 0, "output": f"QNBORCH:{out}\n"}


class AgentDrivenRunTests(unittest.TestCase):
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
        self.fs = FakeVMFilesystem({"/support.orch": SUPPORT, "/docs/screen.png": "PNGDATA"})
        self.patches = [patch("qnb.runtime.workspace", side_effect=self.fs.workspace),
                        patch("qnb.runtime.configure_disk", lambda vm_id: None),
                        patch("qnb.runtime.vm", side_effect=fake_vm)]
        for p in self.patches:
            p.start()
        self.seq = 0

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        for sid in ("cli", "cli-2"):
            mcp_server.hub.close_session(sid)
        collab.staging.reset_for_tests()
        self.env.stop()
        self.tmpdir.cleanup()

    def call(self, name, args, session="cli"):
        self.seq += 1
        resp, _ = mcp_server.handle_jsonrpc_payload(
            {"jsonrpc": "2.0", "id": self.seq, "method": "tools/call", "params": {"name": name, "arguments": args}},
            self.workspace, self.actor, mcp_session_id=session)
        res = resp["result"]
        text = res["content"][0]["text"]
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            payload = text
        return payload, res["isError"], res["content"][1:]

    def register(self):
        out, err, _ = self.call("qnb_orchestrations", {"path": "/support.orch"})
        self.assertFalse(err, out)
        return out

    def register(self):
        out, err, _ = self.call("qnb_orchestrations", {"path": "/support.orch"})
        self.assertFalse(err, out)
        return out

    def step(self, run_id, *results):
        out, err, content = self.call("qnb_orchestration_step", {"run_id": run_id, "results": list(results)})
        self.assertFalse(err, out)
        return out, content

    def test_the_agent_walks_the_graph_step_by_step(self):
        listed = self.register()
        self.assertTrue({"orch_Support_handle", "orch_Support_both", "orch_Support_stamp"} <= {t["tool"] for t in listed["tools"]})

        planned, err, _ = self.call("orch_Support_handle", {"mode": "plan"})
        by_node = {s["node"]: s for s in planned["plan"]}
        self.assertEqual(by_node["triage"]["performer"], "agent")
        self.assertEqual(by_node["stamp"]["performer"], "agent")
        self.assertEqual(by_node["triage"]["outputs"], {"bug": ["diagnose"], "idea": ["research", "log"]})
        self.assertEqual(by_node["pitch"]["preprompts"], ["근거를 들어 한국어로 답하라"])

        run, err, _ = self.call("orch_Support_handle", {"input": "앱이 멈춰요"})
        self.assertFalse(err, run)
        self.assertEqual(run["status"], "waiting")
        self.assertEqual(run["plan"], planned["plan"])
        [step] = run["steps"]
        self.assertEqual((step["node"], step["kind"]), ("triage", "route"))
        self.assertEqual(step["ports"], ["bug", "idea"])
        self.assertEqual(step["cachePrompts"][0]["text"], "QNB는 증명 작업 공간이다.")
        self.assertEqual(step["input"], "앱이 멈춰요")
        self.assertIn("bug, idea", step["respond"])

        bad, err, _ = self.call("qnb_orchestration_step", {"run_id": run["run_id"], "results": [
            {"node": "triage", "route": "spam"}]})
        self.assertTrue(err)

        nxt, content = self.step(run["run_id"], {"node": "triage", "route": "bug"})
        [step] = nxt["steps"]
        self.assertEqual(step["node"], "diagnose")
        self.assertEqual(step["preprompts"], [{"group": "Careful", "text": "근거를 들어 한국어로 답하라"}])
        self.assertNotIn("cachePrompts", step)
        self.assertEqual(step["cacheInEffect"], ["manual"])
        self.assertEqual(step["input"], "앱이 멈춰요")
        pending, _ = self.step(run["run_id"], {"node": "diagnose", "output": "메모리 누수입니다"})
        self.assertEqual(pending["steps"][0]["node"], "stamp")
        done, _ = self.step(run["run_id"], {"node": "stamp", "arguments": "메모리 누수입니다"})
        self.assertEqual(done["output"], "메모리 누수입니다 ✓")
        self.assertEqual(set(done["skipped"]), {"research", "log", "pitch"})
        gone, err, _ = self.call("qnb_orchestration_step", {"run_id": run["run_id"], "results": [{"node": "x"}]})
        self.assertTrue(err)

    def test_parallel_agent_steps_and_the_database_node(self):
        self.register()
        executed = []

        def fake_db(owner, orch_name, sql):
            executed.append((owner, orch_name, sql))
            return {"schema": "o1_support", "statements": [], "rows": [{"similar": 3}]}

        with patch("qnb.orchdb.execute", side_effect=fake_db), \
                patch("qnb.orchdb.describe", return_value={"configured": True, "schema": "o1_support", "tables": {}}):
            run, _, _ = self.call("orch_Support_both", {"input": "다크 모드"})
            self.assertEqual(sorted(s["node"] for s in run["steps"]), ["diagnose", "log", "research"])
            log = next(s for s in run["steps"] if s["node"] == "log")
            self.assertEqual(log["database"]["schema"], "o1_support")
            self.assertIn("sql", log["respond"])
            nxt, _ = self.step(run["run_id"],
                               {"node": "diagnose", "output": "답 A"},
                               {"node": "research", "output": "사례 2건"},
                               {"node": "log", "sql": ["INSERT INTO ideas VALUES ('다크 모드')", "SELECT 3 AS similar"]})
            self.assertEqual(executed[0][1], "Support")
            [pitch] = nxt["steps"]
            self.assertEqual(pitch["input"], {"research": "사례 2건", "log": [{"similar": 3}]})
            nxt, _ = self.step(run["run_id"], {"node": "pitch", "output": "답 B"})
            [pick] = nxt["steps"]
            self.assertEqual((pick["kind"], pick["input"]), ("mux", {"diagnose": "답 A", "pitch": "답 B"}))
            done, _ = self.step(run["run_id"], {"node": "pick", "route": "rewrite", "output": "답 C"})
            self.assertEqual(done["steps"][0]["input"], "답 C")

    def test_cache_prompts_are_given_once_per_session(self):
        self.register()
        first, _, _ = self.call("orch_Support_handle", {"input": "a", "cache_prompt": "짧게 답하라"})
        texts = [c["text"] for c in first["steps"][0]["cachePrompts"]]
        self.assertEqual(texts, ["QNB는 증명 작업 공간이다.", "짧게 답하라"])
        again, _, _ = self.call("orch_Support_handle", {"input": "b"})
        self.assertNotIn("cachePrompts", again["steps"][0])
        self.assertEqual(again["steps"][0]["cacheInEffect"], ["manual", "세션 프롬프트 1"])
        other, _, _ = self.call("orch_Support_handle", {"input": "c"}, session="cli-2")
        self.assertEqual([c["name"] for c in other["steps"][0]["cachePrompts"]], ["manual"])
        mcp_server.hub.close_session("cli")
        fresh, _, _ = self.call("orch_Support_handle", {"input": "d"})
        self.assertEqual([c["name"] for c in fresh["steps"][0]["cachePrompts"]], ["manual"])

    def test_tool_waits_for_bound_arguments(self):
        self.fs._set_file("/list.orch", "orchestration Files\n  start entry\n"
                          "  tool ls = qnb_list_files(path = input.path)\n  flow go\n    entry -> ls\n")
        from qnb.orchestration import Executor
        from unittest.mock import Mock
        call = Mock(return_value=["a.txt"])
        with patch("qnb.orchestration.qnb_executor", return_value=Executor(call_tool=call)):
            run, err, _ = self.call("qnb_orchestration_run", {"path": "/list.orch", "orchestration": "Files",
                                                             "input": {"path": "/docs"}})
            self.assertFalse(err, run)
            call.assert_not_called()
            self.assertEqual(run["steps"][0]["example"]["arguments"], {"path": "/docs"})
            done, _ = self.step(run["run_id"], {"node": "ls", "arguments": {"path": "/src"}})
            call.assert_called_once_with("qnb_list_files", {"path": "/src"})
            self.assertEqual(done["output"], ["a.txt"])

    def test_function_nodes_are_built_in_tools(self):
        self.register()
        out, err, _ = self.call("orch_Support_stamp", {"input": "답"})
        self.assertFalse(err, out)
        self.assertEqual(out["output"], "답 ✓")
        run, _, _ = self.call("orch_Support_handle", {"input": "a"})
        self.assertNotIn("functionTools", run["steps"][0])   # the server runs function nodes itself during a run

    def test_entry_nodes_and_required_inputs(self):
        out, err, _ = self.call("qnb_orchestration_edit", {"path": "/ask.orch", "orchestration": "Ask", "operations": [
            {"op": "add_node", "kind": "start", "name": "q", "media": "text"},
            {"op": "add_node", "kind": "prompt", "name": "answer", "prompt": "답하라"},
            {"op": "add_node", "kind": "prompt", "name": "say", "prompt": "답을 표시한다"},
            {"op": "add_edge", "flow": "go", "edge": "q -> answer"},
            {"op": "add_edge", "flow": "go", "edge": "answer -> say"},
            {"op": "add_node", "kind": "prompt", "name": "free", "prompt": "자유 입력"},
            {"op": "add_edge", "flow": "open", "edge": "free -> say"},
        ]})
        self.assertFalse(err, out)
        self.assertIn("    q -> answer", self.fs.files["/ask.orch"]["text"])
        tools = {t["name"]: t for t in mcp_server.handle_jsonrpc_payload(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, self.workspace, self.actor,
            mcp_session_id="cli")[0]["result"]["tools"]}
        self.assertEqual(tools["orch_Ask_go"]["inputSchema"]["required"], [])
        empty, err, _ = self.call("orch_Ask_go", {})
        self.assertFalse(err)
        self.assertIsNone(empty["steps"][0]["input"])
        run, _, _ = self.call("orch_Ask_go", {"input": "1+1?"})
        self.assertEqual(run["steps"][0]["input"], "1+1?")
        run, _, _ = self.call("orch_Ask_open", {"input": "무엇이든"})
        self.assertEqual((run["steps"][0]["node"], run["steps"][0]["input"]), ("free", "무엇이든"))
        done, _ = self.step(run["run_id"], {"node": "free", "output": "끝"})
        self.assertEqual(done["steps"][0]["input"], "끝")

    def test_a_python_route_is_decided_by_the_server(self):
        FUNCTIONS["size"] = lambda v: "long" if len(v) > 3 else "short"
        self.fs._set_file("/r.orch", "\n".join([
            "orchestration R",
            "  start s",
            "  route size = python agents/r.py:size -> short, long",
            '  prompt shorten = "줄인다"',
            '  prompt out = "최종 답변을 정리한다"',
            "  flow go",
            "    s -> size",
            "    size.short -> out",
            "    size.long -> shorten -> out",
        ]))
        out, err, _ = self.call("qnb_orchestrations", {"path": "/r.orch"})
        self.assertFalse(err, out)
        done, _, _ = self.call("orch_R_go", {"input": "ab"})
        done, _ = self.step(done["run_id"], {"node": "size", "arguments": "ab"})
        self.assertEqual(done["steps"][0]["input"], "ab")
        run, _, _ = self.call("orch_R_go", {"input": "abcdef"})
        run, _ = self.step(run["run_id"], {"node": "size", "arguments": "abcdef"})
        self.assertEqual(run["steps"][0]["node"], "shorten")

    def test_steps_carry_a_ready_example_and_the_next_call(self):
        self.register()
        run, _, _ = self.call("orch_Support_handle", {"input": "a"})
        [step] = run["steps"]
        self.assertEqual(step["example"], {"node": "triage", "route": "<bug | idea 중 하나>"})
        self.assertIn(run["run_id"], run["next"])
        self.assertIn("done이 될 때까지", run["next"])
        nxt, _ = self.step(run["run_id"], {"node": "triage", "route": "bug"})
        self.assertEqual(nxt["steps"][0]["example"], {"node": "diagnose", "output": "<지시를 수행한 결과>"})
        done, _ = self.step(run["run_id"], {"node": "diagnose", "output": "x"})
        self.assertEqual(done["steps"][0]["node"], "stamp")

    def test_common_result_mistakes_are_accepted(self):
        self.register()
        run, _, _ = self.call("orch_Support_handle", {"input": "a"})
        # the exit sent as output, and results as a single object
        nxt, err, _ = self.call("qnb_orchestration_step", {"run_id": run["run_id"], "results": {"node": "triage", "output": "idea"}})
        self.assertFalse(err, nxt)
        self.assertEqual(sorted(s["node"] for s in nxt["steps"]), ["log", "research"])   # diagnose is behind triage.bug
        # {node_name: output} mapping
        with patch("qnb.orchdb.describe", return_value={"configured": True, "schema": "s", "tables": {}}):
            nxt, err, _ = self.call("qnb_orchestration_step", {"run_id": run["run_id"],
                                                               "results": {"research": "사례", "log": "저장함"}})
        self.assertTrue(err)
        self.assertIn("sql", nxt)

    def test_one_bad_result_changes_nothing_and_says_what_to_send(self):
        self.register()
        run, _, _ = self.call("orch_Support_both", {"input": "a"})
        bad, err, _ = self.call("qnb_orchestration_step", {"run_id": run["run_id"], "results": [
            {"node": "diagnose", "output": "답"}, {"node": "research"}]})
        self.assertTrue(err)
        self.assertIn('"node": "research", "output"', bad)
        bad, err, _ = self.call("qnb_orchestration_step", {"run_id": run["run_id"], "results": [{"node": "sign", "output": 1}]})
        self.assertTrue(err)
        self.assertIn("기다리는 단계와 보낼 형식", bad)
        self.assertIn('"node": "diagnose"', bad)   # diagnose was not recorded by the failed call
        duplicate = {"node": "diagnose", "output": "답"}
        _, err, _ = self.call("qnb_orchestration_step", {"run_id": run["run_id"], "results": [duplicate, duplicate]})
        self.assertTrue(err)
        nxt, _ = self.step(run["run_id"], {"node": "diagnose", "output": "답"})
        self.assertEqual(sorted(s["node"] for s in nxt["steps"]), ["log", "research"])

    def test_the_generic_run_tool_uses_the_current_file(self):
        out, err, _ = self.call("qnb_orchestration_run", {"orchestration": "Support", "path": "/support.orch",
                                                          "flow": "handle", "input": "a"})
        self.assertFalse(err, out)
        self.assertEqual(out["steps"][0]["node"], "triage")
        self.fs._set_file("/support.orch", SUPPORT.replace("  flow both", "  flow solo\n    ticket -> diagnose\n\n  flow both"))
        out, err, _ = self.call("qnb_orchestration_run", {"orchestration": "Support", "path": "/support.orch",
                                                          "flow": "solo", "input": "a"})
        self.assertFalse(err, out)
        self.assertEqual(out["steps"][0]["node"], "diagnose")
        missing, err, _ = self.call("qnb_orchestration_run", {"orchestration": "Support"})
        self.assertTrue(err)
        self.assertIn("handle", missing)
        broken, err, _ = self.call("qnb_orchestration_run", {"orchestration": "Support", "path": "/support.orch",
                                                             "flow": "handle"})
        self.assertFalse(err)
        self.assertIsNone(broken["steps"][0]["input"])
        self.fs._set_file("/support.orch", SUPPORT.replace("    ticket -> triage", "    ticket -> ghost"))
        broken, err, _ = self.call("qnb_orchestration_run", {"orchestration": "Support", "path": "/support.orch",
                                                             "flow": "handle", "input": "a"})
        self.assertTrue(err)
        self.assertIn("ghost", broken)

    def test_stdio_timeout_returns_an_error_for_the_request(self):
        with patch("urllib.request.urlopen", side_effect=TimeoutError("timed out")):
            response = mcp_server._post_remote("http://localhost/mcp", "token", "cli", "",
                                               {"jsonrpc": "2.0", "id": 42, "method": "tools/call"})
        self.assertEqual(response["id"], 42)
        self.assertIn("timed out", response["error"]["message"])

    def test_server_instructions_explain_the_protocol(self):
        resp, _ = mcp_server.handle_jsonrpc_payload(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18",
                                                                           "capabilities": {}, "clientInfo": {"name": "t"}}},
            self.workspace, self.actor, mcp_session_id="cli")
        text = resp["result"]["instructions"]
        for needle in ("qnb_orchestration_step", "qnb_orchestration_run", "될 때까지 2)를 반복", "output"):
            self.assertIn(needle, text)


if __name__ == "__main__":
    unittest.main()
