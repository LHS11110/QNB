import importlib.util
import json
import os
import tempfile
import threading
import types as py_types
import unittest
from pathlib import Path
from unittest.mock import patch

from qnb import catagents, mcp_server, runtime, store

HAS_FLASK = importlib.util.find_spec("flask") is not None
HAS_GOOGLE_GENAI = importlib.util.find_spec("google.genai") is not None


class CategoricalAgentEngineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, {"QNB_DATABASE": str(Path(tmp.name) / "db.sqlite3"), "QNB_SECRET_KEY": "test-secret"})
        env.start()
        self.addCleanup(env.stop)
        store.initialize()
        with store.database() as db:
            db.execute("INSERT INTO accounts (id, email, password, vm_id, email_verified) VALUES (1, 'cat@test', 'pw', 1900000001, 1)")

    def test_port_type_tensor_wire_check_and_json_schema(self):
        a = catagents.PortType.from_raw({"x": {"type": "integer", "required": True}, "tag": {"type": "string", "enum": ["a", "b"]}})
        b = catagents.PortType.from_raw({"y": {"type": "boolean", "required": True}})
        ab = catagents.tensor_ports(a, b, strict_disjoint=True)
        schema = ab.to_json_schema()
        self.assertEqual(schema["type"], "object")
        self.assertIn("y", schema["properties"])
        self.assertEqual(catagents.check_wire(ab, b), [])

        bad = catagents.PortType.from_raw({"x": {"type": "boolean", "required": True}, "missing": {"type": "string", "required": True}})
        errs = catagents.check_wire(ab, bad)
        self.assertEqual(len(errs), 2)

        with self.assertRaises(catagents.CategoricalTypeError):
            catagents.tensor_ports(a, catagents.PortType.from_raw({"x": {"type": "string"}}))

    def test_lens_laws_valid_and_invalid(self):
        outer_dom = catagents.PortType.from_raw({"project": "string", "code": "string"})
        inner_dom = catagents.PortType.from_raw({"code": "string"})
        inner_cod = catagents.PortType.from_raw({"improved_code": "string"})

        good = catagents.Lens("good", {"code": "code"}, {"improved_code": "code"})
        res_good = good.check_laws(outer_dom, inner_dom, inner_cod)
        self.assertTrue(res_good["ok"], res_good)
        self.assertEqual(res_good["laws"], {"getPut": True, "putGet": True, "putPut": True})

        bad = catagents.Lens("conflict", {"code": "code"}, {"improved_code": "code", "alt": "code"})
        res_bad = bad.check_laws(outer_dom, inner_dom, catagents.PortType.from_raw({"improved_code": "string", "alt": "string"}))
        self.assertFalse(res_bad["ok"])
        self.assertTrue(any("Put-Put" in msg for msg in res_bad["errors"]))

    def test_compile_errors_for_invalid_combinators(self):
        bad_compose = {
            "id": "c",
            "kind": "compose",
            "steps": [
                {"id": "s1", "kind": "agent", "dom": {"q": "string"}, "cod": {"wrong_out": "string"}},
                {"id": "s2", "kind": "agent", "dom": {"need_int": "integer"}, "cod": {"done": "boolean"}},
            ],
        }
        c_res = catagents.compile_workflow_json(bad_compose)
        self.assertFalse(c_res["ok"])
        self.assertTrue(any("need_int" in e["message"] for e in c_res["errors"]))

        bad_coprod = {
            "id": "cp",
            "kind": "coproduct",
            "routeField": "kind",
            "branches": {
                "a": {"id": "ba", "kind": "agent", "dom": {"x": "string"}, "cod": {"res": "string"}},
                "b": {"id": "bb", "kind": "agent", "dom": {"x": "string"}, "cod": {"res": "integer"}},
            },
        }
        cp_res = catagents.compile_workflow_json(bad_coprod)
        self.assertFalse(cp_res["ok"])

        bad_trace = {
            "id": "tr",
            "kind": "trace",
            "gateField": "nonexistent_gate",
            "feedbackType": {"diag": "string"},
            "body": {"id": "b1", "kind": "agent", "dom": {"x": "string"}, "cod": {"y": "string"}},
        }
        tr_res = catagents.compile_workflow_json(bad_trace)
        self.assertFalse(tr_res["ok"])

    def test_parallel_concurrent_execution_pullback_coproduct_and_traced_cat_self_repair(self):
        # 1) Parallel genuinely runs two branches concurrently on separate threads
        barrier = threading.Barrier(2, timeout=3.0)

        def parallel_handler(box_id, **_kwargs):
            barrier.wait()
            if box_id == "p_left":
                return {"left_note": "ok-left"}
            return {"right_note": "ok-right"}

        par_spec = {
            "id": "par",
            "kind": "parallel",
            "mode": "fanout",
            "branches": [
                {"id": "p_left", "kind": "agent", "dom": {"topic": "string"}, "cod": {"left_note": "string"}},
                {"id": "p_right", "kind": "agent", "dom": {"topic": "string"}, "cod": {"right_note": "string"}},
            ],
        }
        par_res = catagents.execute_workflow(
            par_spec,
            {"topic": "monoidal tensor"},
            transport=catagents.MockGeminiTransport(parallel_handler),
        )
        self.assertTrue(par_res["ok"], par_res)
        self.assertEqual(par_res["output"], {"left_note": "ok-left", "right_note": "ok-right"})

        # 2) Pullback: agreement skips mediator when mediatorMode=on_disagreement; disagreement triggers mediator
        pb_spec = {
            "id": "pb",
            "kind": "pullback",
            "leftKey": "verdict",
            "rightKey": "verdict",
            "mediatorMode": "on_disagreement",
            "left": {"id": "l", "kind": "agent", "dom": {"q": "string"}, "cod": {"verdict": "string"}},
            "right": {"id": "r", "kind": "agent", "dom": {"q": "string"}, "cod": {"verdict": "string"}},
            "mediator": {"id": "m", "kind": "agent", "dom": {"fiber_value": "string"}, "cod": {"resolution": "string"}},
        }
        agree_res = catagents.execute_workflow(
            pb_spec, {"q": "check"},
            transport=catagents.MockGeminiTransport(lambda box_id, **_: {"verdict": "pass"} if box_id in ("l", "r") else {"resolution": "unused"}),
        )
        self.assertTrue(agree_res["output"]["agreed"])
        self.assertTrue(any(t["nodeId"] == "m" and t["status"] == "skipped" for t in agree_res["trace"]))

        disagree_res = catagents.execute_workflow(
            pb_spec, {"q": "check"},
            transport=catagents.MockGeminiTransport(
                lambda box_id, **_: {"verdict": "pass"} if box_id == "l" else ({"verdict": "fail"} if box_id == "r" else {"resolution": "mediated-fail"})
            ),
        )
        self.assertFalse(disagree_res["output"]["agreed"])
        self.assertEqual(disagree_res["output"]["resolution"], "mediated-fail")

        # 3) Traced CatDB preset with REAL QNB .cat formal verifier looping iteration 1 -> iteration 2
        traced_preset = catagents.PRESET_WORKFLOWS[0]["spec"]
        trace_res = catagents.execute_workflow(
            traced_preset,
            catagents.PRESET_WORKFLOWS[0]["sampleInput"],
            dry_run=True,
        )
        self.assertTrue(trace_res["ok"], trace_res)
        self.assertTrue(trace_res["output"]["verified"])
        trace_summary = [t for t in trace_res["trace"] if t["nodeId"] == "trace_loop"][-1]
        self.assertEqual(trace_summary["iterations"], 2)
        self.assertTrue(trace_summary["gatePassed"])

        # 4) Coproduct preset routing
        coprod_res = catagents.execute_workflow(
            catagents.PRESET_WORKFLOWS[2]["spec"],
            {"request": "schema DB 설계해줘"},
            dry_run=True,
        )
        self.assertTrue(coprod_res["ok"], coprod_res)
        self.assertTrue(any(t.get("selectedRoute") == "cat_schema" for t in coprod_res["trace"]))

    @unittest.skipUnless(HAS_GOOGLE_GENAI, "google-genai required to test GoogleGenAITransport two-phase protocol")
    def test_google_genai_transport_two_phase_never_mixes_tools_and_json_schema(self):
        recorded_calls = []

        class _FakeModels:
            def generate_content(self, *, model, contents, config):
                recorded_calls.append({
                    "model": model,
                    "has_tools": bool(getattr(config, "tools", None)),
                    "mime": getattr(config, "response_mime_type", None),
                    "has_schema": bool(getattr(config, "response_json_schema", None)),
                })
                call_idx = len(recorded_calls)
                if call_idx == 1:
                    # Phase 1 tool call request
                    fc = py_types.SimpleNamespace(name="cat_verify", args={"source": "category C\nobject A\n"})
                    content = py_types.SimpleNamespace(role="model", parts=[])
                    return py_types.SimpleNamespace(
                        function_calls=[fc],
                        candidates=[py_types.SimpleNamespace(content=content)],
                        text="",
                    )
                if call_idx == 2:
                    # Phase 1 stops tool calling
                    content = py_types.SimpleNamespace(role="model", parts=[])
                    return py_types.SimpleNamespace(
                        function_calls=[],
                        candidates=[py_types.SimpleNamespace(content=content)],
                        text="cat_verify confirmed objectCount=1",
                    )
                # Phase 2 JSON projection
                return py_types.SimpleNamespace(
                    function_calls=[],
                    candidates=[],
                    text=json.dumps({"verified_summary": "objectCount=1 confirmed"}),
                )

        fake_client = py_types.SimpleNamespace(models=_FakeModels())
        transport = catagents.GoogleGenAITransport("fake-key", client_factory=lambda _k: fake_client)
        spec = {
            "id": "single",
            "kind": "agent",
            "label": "Tool Agent",
            "tools": ["cat_verify"],
            "dom": {"goal": {"type": "string", "required": True}},
            "cod": {"verified_summary": {"type": "string", "required": True}},
        }
        res = catagents.execute_workflow(spec, {"goal": "verify C"}, transport=transport)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["output"]["verified_summary"], "objectCount=1 confirmed")
        self.assertEqual(len(recorded_calls), 3)
        # Crucially: Phase 1 calls have tools and NO JSON mime; Phase 2 call has JSON mime and NO tools
        for c in recorded_calls[:2]:
            self.assertTrue(c["has_tools"])
            self.assertIsNone(c["mime"])
        self.assertFalse(recorded_calls[2]["has_tools"])
        self.assertEqual(recorded_calls[2]["mime"], "application/json")
        self.assertTrue(recorded_calls[2]["has_schema"])

    def test_encrypted_key_storage_and_workflow_crud(self):
        secret = "AIzaSyTestSecretKey987654321"
        cfg = store.set_agent_config(1, api_key=secret, default_model="gemini-3.5-flash")
        self.assertTrue(cfg["hasAccountKey"])
        self.assertEqual(cfg["keyHint"], "AIza…4321")
        self.assertEqual(cfg["defaultModel"], "gemini-3.5-flash")

        with store.database() as db:
            row = db.execute("SELECT key_ciphertext FROM account_agent_keys WHERE account_id = 1").fetchone()
        self.assertNotIn(secret, row["key_ciphertext"])
        self.assertEqual(store.resolve_gemini_api_key(1), secret)

        cleared = store.set_agent_config(1, clear_key=True)
        self.assertFalse(cleared["hasAccountKey"])
        self.assertEqual(cleared["keyHint"], "")

        wf = store.save_agent_workflow(1, name="내 워크플로우", spec=catagents.PRESET_WORKFLOWS[0]["spec"])
        listed = store.list_agent_workflows(1)
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["id"], wf["id"])
        self.assertTrue(store.delete_agent_workflow(1, wf["id"])["deleted"])
        self.assertEqual(store.list_agent_workflows(1), [])

    @unittest.skipUnless(HAS_FLASK, "Flask required for /api/agents/* HTTP route tests")
    def test_flask_agent_routes_and_mcp_compile_tool(self):
        from qnb.app import COOKIE, app

        client = app.test_client()
        tok = secrets_token = "test-session-" + runtime.digest("1")[:16]
        with store.database() as db:
            db.execute(
                "INSERT INTO sessions (token_hash, account_id, expires) VALUES (?, 1, unixepoch() + 3600)",
                (runtime.digest(secrets_token),),
            )
        client.set_cookie(COOKIE, tok)

        r_cfg = client.get("/api/agents/config")
        self.assertEqual(r_cfg.status_code, 200)
        self.assertFalse(r_cfg.get_json()["config"]["hasAccountKey"])

        r_set = client.post("/api/agents/config", json={"apiKey": "AIzaRouteTestKey1234", "defaultModel": "gemini-flash-latest"})
        self.assertEqual(r_set.status_code, 200)
        self.assertEqual(r_set.get_json()["config"]["keyHint"], "AIza…1234")

        r_wf = client.get("/api/agents/workflows")
        self.assertEqual(r_wf.status_code, 200)
        self.assertGreaterEqual(len(r_wf.get_json()["presets"]), 4)

        preset_spec = r_wf.get_json()["presets"][0]["spec"]
        r_comp = client.post("/api/agents/compile", json={"spec": preset_spec})
        self.assertEqual(r_comp.status_code, 200)
        self.assertTrue(r_comp.get_json()["ok"])

        r_run = client.post("/api/agents/run", json={
            "spec": preset_spec,
            "inputs": {"goal": "부서와 직원 DB 설계"},
            "dryRun": True,
        })
        self.assertEqual(r_run.status_code, 200)
        self.assertTrue(r_run.get_json()["ok"])
        self.assertTrue(r_run.get_json()["output"]["verified"])

        r_save = client.post("/api/agents/workflows", json={"name": "API Saved", "spec": preset_spec})
        self.assertEqual(r_save.status_code, 200)
        wf_id = r_save.get_json()["workflow"]["id"]

        r_del = client.post("/api/agents/workflows/delete", json={"id": wf_id})
        self.assertEqual(r_del.status_code, 200)
        self.assertTrue(r_del.get_json()["deleted"])

        # MCP qnb_compile_agent_workflow static verifier tool
        mcp_res = mcp_server._call_tool(
            "qnb_compile_agent_workflow",
            {"spec": preset_spec},
            {"owner_id": 1, "owner_email": "cat@test", "vm_id": 1900000001, "shared": False},
            {"accountId": 1},
            "mcp-test",
        )
        self.assertTrue(mcp_res["ok"])


if __name__ == "__main__":
    unittest.main()
