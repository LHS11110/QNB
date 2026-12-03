import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from qnb import reviews, store
from qnb.runtime import RequestError


class ReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, {"QNB_DATABASE": str(Path(tmp.name) / "db")})
        env.start()
        self.addCleanup(env.stop)
        store.initialize()
        with store.database() as db:
            db.execute("INSERT INTO accounts(id,email,password,vm_id) VALUES(1,'user@test','pw',1)")
        self.files = {"/a.py": "def f(): return 1", "/b.py": "x=1", "/proof.lean": "proof"}
        self.scope = (1, 1)

    def action(self, action, **args):
        return reviews.human(self.scope, dict(action=action, **args), self.files.__getitem__)

    def create(self, path="/a.py", **args):
        return self.action("create", path=path, requirement="change", **args)["id"]

    def submit(self, task):
        return reviews.submit(self.scope, "worker", task, {"vm_id": 1}, self.files.__getitem__)

    def test_step_order_and_snapshot_comparison(self):
        task = self.create(steps=["수정 위치 확인", "반환값 수정"])
        claimed = reviews.claim(self.scope, "worker")
        self.assertEqual(len(claimed["steps"]), 2)
        self.files["/a.py"] = "def f(): return 2"
        with self.assertRaises(RequestError):
            self.submit(task)
        with self.assertRaises(RequestError):
            reviews.finish_step(self.scope, "worker", {"id": task, "position": 2, "result": "완료"})
        for position in (1, 2):
            reviews.finish_step(self.scope, "worker", {"id": task, "position": position, "result": "확인"})
        self.submit(task)
        self.files["/a.py"] = "later edit"
        pair = self.action("detail", id=task)["comparison"]
        self.assertEqual(pair["before"], ["def f(): return 1"])
        self.assertEqual(pair["after"], ["def f(): return 2"])
        self.assertEqual(pair["groups"], [("replace", 0, 1, 0, 1)])
        self.action("rework", id=task, revision=1, feedback="다시 점검")
        self.assertTrue(all(step["result"] is None for step in reviews.claim(self.scope, "worker")["steps"]))

    def test_feedback_controls_scheduling_and_approval(self):
        task = self.create()
        self.assertEqual(reviews.claim(self.scope, "worker")["id"], task)
        self.files["/a.py"] = "def f(): return 2"
        self.submit(task)
        report = self.action("detail", id=task)
        self.assertEqual(report["symbols"], [{"name": "f()", "change": "수정"}])
        self.assertEqual(len(report["behavior"]), 2)
        self.create("/b.py")
        self.action("understanding", id=task, revision=1, value="learning")
        self.assertEqual(reviews.claim(self.scope, "other")["state"], "paused")
        self.action("understanding", id=task, revision=2, value="understood")
        self.assertEqual(reviews.claim(self.scope, "other")["state"], "running")
        self.files["/a.py"] += "\n"
        with self.assertRaises(RequestError):
            self.action("approve", id=task, revision=3)
        self.action("rework", id=task, revision=3, feedback="설명을 추가하세요")
        self.assertEqual(reviews.claim(self.scope, "worker")["feedback"], "설명을 추가하세요")

    def test_lean_failure_and_stale_evidence_block_approval(self):
        task = self.create(leanPath="/proof.lean", theorem="f_spec")
        reviews.claim(self.scope, "worker")
        self.files["/a.py"] += "\n"
        with patch("qnb.verification.check_theorem", return_value=(False, "failed")):
            self.submit(task)
        self.action("understanding", id=task, revision=1, value="understood")
        with self.assertRaises(RequestError):
            self.action("approve", id=task, revision=2)
        self.action("rework", id=task, revision=2, feedback="증명 수정")
        reviews.claim(self.scope, "worker")
        with patch("qnb.verification.check_theorem", return_value=(True, "ok")):
            self.submit(task)
        self.action("understanding", id=task, revision=4, value="understood")
        self.files["/proof.lean"] += " changed"
        with self.assertRaises(RequestError):
            self.action("approve", id=task, revision=5)
        self.files["/proof.lean"] = "proof"
        self.assertEqual(self.action("approve", id=task, revision=5)["state"], "approved")

    def test_http_and_mcp_use_the_same_queue(self):
        from qnb.app import app
        client = app.test_client()
        account = {"id": 1, "email": "a@test"}
        workspace = {"owner_id": 1, "vm_id": 1, "owner_email": "a@test"}
        headers = {"Authorization": "Bearer test", "Mcp-Session-Id": "review-test"}

        def rpc(tool, args):
            res = client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                              "params": {"name": tool, "arguments": args}})
            result = res.get_json()["result"]
            self.assertFalse(result["isError"], result)
            import json
            return json.loads(result["content"][0]["text"])

        with patch("qnb.app.session_context", return_value=(account, workspace)), \
             patch("qnb.store.authenticate_mcp_token", return_value=(account, workspace)), \
             patch("qnb.collab.staging.read_effective_text", side_effect=lambda owner, vm, path: self.files[path]):
            task = client.post("/api/reviews", json={"action": "create", "requirement": "change", "path": "/a.py"}).get_json()["id"]
            self.assertEqual(rpc("qnb_review_claim", {})["id"], task)
            self.files["/a.py"] += "\n"
            self.assertEqual(rpc("qnb_review_submit", {"id": task})["state"], "review")
            self.assertEqual(client.get("/api/reviews").get_json()["tasks"][0]["state"], "review")
            self.assertEqual(client.post("/api/reviews", headers=headers, json={"action": "approve"}).status_code, 403)
