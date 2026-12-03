import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from qnb import collab, mcp_server, runtime, store

HAS_FLASK = importlib.util.find_spec("flask") is not None


class FakeVMFilesystem:
    """In-memory mock of a VM /workspace filesystem enforcing fileId/etag semantics."""

    def __init__(self, initial_files=None):
        self.files = {}  # path -> {"text": str, "fileId": str, "etag": str, "resourceId": str}
        self.dirs = {"/"}
        self.seq = 0
        for p, text in (initial_files or {}).items():
            self._set_file(p, text)

    def _set_file(self, path, text, *, file_id=None):
        self.seq += 1
        fid = file_id or f"fid-{self.seq}"
        etag = runtime.digest(text)
        rid = f"dev:ino:{self.seq}"
        self.files[path] = {"text": text, "fileId": fid, "etag": etag, "resourceId": rid}
        parent = path.rsplit("/", 1)[0] or "/"
        while parent and parent != "/":
            self.dirs.add(parent)
            parent = parent.rsplit("/", 1)[0] or "/"

    def workspace(self, vm_id, operation, file_path, **fields):
        if operation == "stat":
            if file_path in self.files:
                return {"type": "file", "size": len(self.files[file_path]["text"].encode()), "resourceId": self.files[file_path]["resourceId"]}
            if file_path in self.dirs:
                return {"type": "directory", "size": 0, "resourceId": f"dir:{file_path}"}
            raise runtime.RequestError("VM에서 파일을 찾을 수 없습니다.", 404)

        if operation == "list":
            if file_path not in self.dirs:
                raise runtime.RequestError("폴더를 찾을 수 없습니다.", 404)
            prefix = "" if file_path == "/" else file_path
            depth = len([p for p in file_path.split("/") if p])
            out = []
            for d in sorted(self.dirs):
                if d == "/":
                    continue
                parts = [p for p in d.split("/") if p]
                if len(parts) == depth + 1 and (file_path == "/" or d.startswith(prefix + "/")):
                    out.append([parts[-1], "directory"])
            for p in sorted(self.files):
                parts = [x for x in p.split("/") if x]
                if len(parts) == depth + 1 and (file_path == "/" or p.startswith(prefix + "/")):
                    out.append([parts[-1], "file"])
            return {"entries": out, "cursor": None}

        if operation == "read":
            if file_path not in self.files:
                raise runtime.RequestError("VM에서 파일을 찾을 수 없습니다.", 404)
            f = self.files[file_path]
            return {"fileId": f["fileId"], "etag": f["etag"], "resourceId": f["resourceId"], "content": runtime.b64(f["text"].encode())}

        if operation == "mkdir":
            self.dirs.add(file_path)
            return {"path": file_path, "operation": "mkdir"}

        if operation == "write":
            import base64
            text = base64.b64decode(fields["content"]).decode("utf-8")
            if fields.get("create"):
                if file_path in self.files:
                    raise runtime.RequestError("같은 이름의 파일이 있습니다.", 409)
                self._set_file(file_path, text)
            else:
                if file_path not in self.files:
                    raise runtime.RequestError("VM에서 파일을 찾을 수 없습니다.", 404)
                cur = self.files[file_path]
                if fields.get("etag") != cur["etag"] or fields.get("fileId") != cur["fileId"]:
                    raise runtime.RequestError("충돌", 409)
                self._set_file(file_path, text, file_id=cur["fileId"])
            f = self.files[file_path]
            return {"fileId": f["fileId"], "etag": f["etag"], "resourceId": f["resourceId"]}

        if operation == "rename":
            target = fields["target"]
            if file_path in self.files:
                self.files[target] = self.files.pop(file_path)
                return {"path": file_path, "target": target}
            if file_path in self.dirs:
                self.dirs.discard(file_path)
                self.dirs.add(target)
                prefix = file_path + "/"
                for p in list(self.files):
                    if p.startswith(prefix):
                        self.files[target + p[len(file_path):]] = self.files.pop(p)
                return {"path": file_path, "target": target}
            raise runtime.RequestError("VM에서 파일을 찾을 수 없습니다.", 404)

        if operation == "delete":
            if file_path in self.files:
                self.files.pop(file_path)
                return {"path": file_path}
            if file_path in self.dirs:
                prefix = file_path + "/"
                children = [p for p in self.files if p.startswith(prefix)]
                if children and not fields.get("recursive"):
                    raise runtime.RequestError("비어 있는 폴더만 삭제할 수 있습니다.", 409)
                for p in children:
                    self.files.pop(p, None)
                self.dirs.discard(file_path)
                return {"path": file_path}
            raise runtime.RequestError("VM에서 파일을 찾을 수 없습니다.", 404)

        raise AssertionError(f"Unexpected op: {operation}")


class CollabStagingAndMcpTests(unittest.TestCase):
    def setUp(self):
        collab.staging.reset_for_tests()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.env_patch = patch.dict(os.environ, {"QNB_DATABASE": str(Path(self.tmpdir.name) / "qnb.sqlite3")})
        self.env_patch.start()
        store.initialize()
        with store.database() as db:
            db.execute("INSERT INTO accounts (id, email, password, vm_id) VALUES (1, 'alice@example.test', 'pw', 1900000000)")
            db.execute("INSERT INTO accounts (id, email, password, vm_id) VALUES (2, 'bob@example.test', 'pw', 1900000001)")
        self.workspace = {"owner_id": 1, "owner_email": "alice@example.test", "vm_id": 1900000000, "shared": False}
        self.alice = {"accountId": 1, "email": "alice@example.test", "nickname": "alice", "kind": "browser"}
        self.bob = {"accountId": 2, "email": "bob@example.test", "nickname": "bob", "kind": "browser"}

    def tearDown(self):
        collab.staging.reset_for_tests()
        self.env_patch.stop()
        self.tmpdir.cleanup()

    def test_concurrent_yjs_staging_explicit_save_and_zero_user_unstage(self):
        fs = FakeVMFilesystem({"/Proof.lean": "line1\nline2\nline3\n"})
        bridge = collab.staging.bridge
        with patch("qnb.runtime.workspace", side_effect=fs.workspace):
            q_a, _ = collab.staging.register_client(1, "ws-a", self.alice)
            q_b, _ = collab.staging.register_client(1, "ws-b", self.bob)

            open_a = collab.staging.open_file(self.workspace, "/Proof.lean", "ws-a", self.alice, include_doc=True)
            open_b = collab.staging.open_file(self.workspace, "/Proof.lean", "ws-b", self.bob, include_doc=True)
            self.assertEqual(open_a["activeCount"], 1)
            self.assertEqual(open_b["activeCount"], 2)
            self.assertEqual(open_a["docId"], open_b["docId"])

            # Both Alice and Bob edit their own copies of the same initial document
            upd_a = bridge.client_update(open_a["docBase64"], "line1-alice\nline2\nline3\n")["update"]
            upd_b = bridge.client_update(open_b["docBase64"], "line1\nline2\nline3-bob\n")["update"]

            collab.staging.edit_file(self.workspace, "/Proof.lean", "ws-a", self.alice, update=upd_a, doc_id=open_a["docId"])
            res_b = collab.staging.edit_file(self.workspace, "/Proof.lean", "ws-b", self.bob, update=upd_b, doc_id=open_b["docId"])

            # Merged in the staged document WITHOUT modifying the VM filesystem
            self.assertEqual(collab.staging.get_staged_text_if_any(1, "/Proof.lean"), "line1-alice\nline2\nline3-bob\n")
            self.assertTrue(res_b["dirty"])
            self.assertNotIn("text", res_b)  # browsers get no full text back per edit
            self.assertEqual(fs.files["/Proof.lean"]["text"], "line1\nline2\nline3\n")

            # Each edit is relayed as the client's own update, never as the whole document
            events_a = []
            while not q_a.empty():
                events_a.append(q_a.get_nowait())
            patches = [ev for ev in events_a if ev.get("type") == "stage_patch"]
            self.assertEqual([ev["update"] for ev in patches], [upd_a, upd_b])
            self.assertTrue(all("text" not in ev and "docBase64" not in ev for ev in patches))
            self.assertEqual(patches[1]["originSessionId"], "ws-b")

            # Explicit save flushes to VM filesystem
            saved = collab.staging.save_file(self.workspace, "/Proof.lean", self.alice)
            self.assertFalse(saved["dirty"])
            self.assertTrue(saved["staged"])
            self.assertEqual(fs.files["/Proof.lean"]["text"], "line1-alice\nline2\nline3-bob\n")

            # Further edits after explicit save stay staged only in memory/DB
            res_b2 = collab.staging.edit_file(self.workspace, "/Proof.lean", "ws-b", self.bob, new_text="line1-alice\nline2-edited\nline3-bob\n")
            self.assertTrue(res_b2["dirty"])
            self.assertEqual(fs.files["/Proof.lean"]["text"], "line1-alice\nline2\nline3-bob\n")

            # Alice closes -> Bob still active (1 user) -> stays staged, NOT yet saved to disk
            close_a = collab.staging.close_file(self.workspace, "/Proof.lean", "ws-a", self.alice)
            self.assertEqual(close_a["activeCount"], 1)
            self.assertFalse(close_a["unstaged"])
            self.assertEqual(fs.files["/Proof.lean"]["text"], "line1-alice\nline2\nline3-bob\n")

            # Bob disconnects/closes -> 0 active users -> auto-save to VM filesystem and unstage!
            close_b = collab.staging.close_file(self.workspace, "/Proof.lean", "ws-b", self.bob)
            self.assertEqual(close_b["activeCount"], 0)
            self.assertTrue(close_b["autoSaved"])
            self.assertTrue(close_b["unstaged"])
            self.assertEqual(fs.files["/Proof.lean"]["text"], "line1-alice\nline2-edited\nline3-bob\n")
            self.assertEqual(collab.staging.list_staged(1)["stagedFiles"], [])
            with store.database() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM staged_docs").fetchone()[0], 0)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM staged_doc_updates").fetchone()[0], 0)
            self.assertIsNotNone(q_b)

    def test_each_session_keeps_its_own_cursor_with_column(self):
        fs = FakeVMFilesystem({"/a.py": "x = 1\ny = 2\n"})
        drain = lambda q: [q.get_nowait() for _ in range(q.qsize())]
        with patch("qnb.runtime.workspace", side_effect=fs.workspace):
            q_a, _ = collab.staging.register_client(1, "ws-a", self.alice)
            q_b, _ = collab.staging.register_client(1, "ws-b", self.bob)
            collab.staging.open_file(self.workspace, "/a.py", "ws-a", self.alice)
            collab.staging.open_file(self.workspace, "/a.py", "ws-b", self.bob)
            drain(q_a), drain(q_b)
            collab.staging.update_cursor(1, "/a.py", "ws-a", self.alice, 2, 3)
            collab.staging.update_cursor(1, "/a.py", "ws-b", self.bob, 1, 0)
            # each session hears only the other one's move, never its own
            self.assertEqual(len([ev for ev in drain(q_a) if ev["type"] == "stage_presence"]), 1)
            last_b = [ev for ev in drain(q_b) if ev["type"] == "stage_presence"]
            self.assertEqual(len(last_b), 1)
            self.assertEqual({c["sessionId"]: c["cursorCol"] for c in last_b[0]["collaborators"]}, {"ws-a": 3, "ws-b": None})
            cursors = {c["sessionId"]: (c["accountId"], c["cursorLine"], c["cursorCol"])
                       for c in collab.staging._room(1).files["/a.py"].collaborators()}
            self.assertEqual(cursors, {"ws-a": (1, 2, 3), "ws-b": (2, 1, 0)})
            # unchanged position: no broadcast; invalid input: ignored
            collab.staging.update_cursor(1, "/a.py", "ws-a", self.alice, 2, 3)
            collab.staging.update_cursor(1, "/a.py", "ws-a", self.alice, 0, 1)
            collab.staging.update_cursor(1, "/a.py", "ws-a", self.alice, 2, -1)
            collab.staging.update_cursor(1, "/a.py", "ws-a", self.alice, True, 1)
            self.assertEqual(drain(q_b), [])
            # a session that has not opened the file gets no cursor there
            collab.staging.register_client(1, "ws-c", self.bob)
            collab.staging.update_cursor(1, "/a.py", "ws-c", self.bob, 1, 1)
            self.assertNotIn("ws-c", {c["sessionId"] for c in collab.staging._room(1).files["/a.py"].collaborators()})

    def test_edit_from_copy_of_unstaged_document_is_refused_not_merged(self):
        """When the server lost the document (restart), it is created again from disk; an old copy must
        re-attach (410) instead of being merged, which would duplicate the text."""
        fs = FakeVMFilesystem({"/s.py": "hello\n"})
        bridge = collab.staging.bridge
        with patch("qnb.runtime.workspace", side_effect=fs.workspace):
            collab.staging.register_client(1, "ws-a", self.alice)
            opened = collab.staging.open_file(self.workspace, "/s.py", "ws-a", self.alice, include_doc=True)
            typed = bridge.client_update(opened["docBase64"], "hello world\n")
            collab.staging.edit_file(self.workspace, "/s.py", "ws-a", self.alice,
                                     update=typed["update"], doc_id=opened["docId"])
            collab.staging.unregister_client(1, "ws-a")  # connection dropped: flushed and unstaged
            self.assertEqual(fs.files["/s.py"]["text"], "hello world\n")
            collab.staging.reset_for_tests()  # server restart: retired documents are gone
            collab.staging.register_client(1, "ws-b", self.alice)
            more = bridge.client_update(typed["state"], "hello world!\n")
            with self.assertRaises(runtime.RequestError) as caught:
                collab.staging.edit_file(self.workspace, "/s.py", "ws-b", self.alice,
                                         update=more["update"], doc_id=opened["docId"])
            self.assertEqual(caught.exception.status, collab.STALE_DOC_STATUS)
            # a copy of the document the server holds now is accepted
            reopened = collab.staging.open_file(self.workspace, "/s.py", "ws-b", self.alice, include_doc=True)
            self.assertNotEqual(reopened["docId"], opened["docId"])
            again = bridge.client_update(reopened["docBase64"], "hello world!\n")
            res = collab.staging.edit_file(self.workspace, "/s.py", "ws-b", self.alice,
                                           update=again["update"], doc_id=reopened["docId"])
            self.assertTrue(res["dirty"])
            self.assertEqual(collab.staging.get_staged_text_if_any(1, "/s.py"), "hello world!\n")

    def test_restaging_continues_the_retired_document_so_old_copies_still_merge(self):
        """A tab that lost its connection while typing keeps merging after the file was unstaged and
        staged again (even with the disk changed meanwhile): its edits and everyone else's survive."""
        fs = FakeVMFilesystem({"/m.py": "one\ntwo\n"})
        with patch("qnb.runtime.workspace", side_effect=fs.workspace):
            bridge = collab.staging.bridge
            collab.staging.register_client(1, "ws-a", self.alice)
            opened = collab.staging.open_file(self.workspace, "/m.py", "ws-a", self.alice, include_doc=True)
            collab.staging.unregister_client(1, "ws-a")  # alice's connection drops
            offline = bridge.client_update(opened["docBase64"], "one alice\ntwo\n")
            fs.files["/m.py"]["text"] = "zero\none\ntwo\n"  # e.g. a git checkout in the terminal
            collab.staging.register_client(1, "ws-b", self.bob)
            reopened = collab.staging.open_file(self.workspace, "/m.py", "ws-b", self.bob)
            self.assertEqual(reopened["docId"], opened["docId"])
            collab.staging.edit_file(self.workspace, "/m.py", "ws-b", self.bob,
                                     new_text="zero\none\ntwo bob\n")
            collab.staging.register_client(1, "ws-a2", self.alice)
            collab.staging.edit_file(self.workspace, "/m.py", "ws-a2", self.alice,
                                     update=offline["update"], doc_id=opened["docId"],
                                     auto_unstage_if_zero=False)
            self.assertEqual(collab.staging.get_staged_text_if_any(1, "/m.py"), "zero\none alice\ntwo bob\n")
            # deleting the file forgets its history: a new file at that path starts a new document
            collab.staging.close_file(self.workspace, "/m.py", "ws-b")
            self.assertIn("/m.py", collab.staging._room(1).retired)
            collab.staging.mutate_fs(self.workspace, self.bob, "delete", "/m.py")
            self.assertNotIn("/m.py", collab.staging._room(1).retired)

    def _stored(self):
        with store.database() as db:
            row = db.execute("SELECT snapshot, disk_text FROM staged_docs").fetchone()
            updates = db.execute("SELECT seq, data FROM staged_doc_updates ORDER BY seq").fetchall()
        return row, updates

    def test_an_edit_stores_only_its_update_and_updates_are_compacted(self):
        fs = FakeVMFilesystem({"/big.txt": "x" * 200_000 + "\n"})
        bridge = collab.staging.bridge
        with patch("qnb.runtime.workspace", side_effect=fs.workspace):
            collab.staging.register_client(1, "ws-a", self.alice)
            opened = collab.staging.open_file(self.workspace, "/big.txt", "ws-a", self.alice, include_doc=True)
            snapshot_before, _ = self._stored()
            state = opened["docBase64"]
            for i in range(3):
                step = bridge.client_update(state, "y" * (i + 1) + "x" * 200_000 + "\n")
                state = step["state"]
                collab.staging.edit_file(self.workspace, "/big.txt", "ws-a", self.alice,
                                         update=step["update"], doc_id=opened["docId"])
            row, updates = self._stored()
            # the snapshot row was not rewritten; each edit added one small row
            self.assertEqual(row["snapshot"], snapshot_before["snapshot"])
            self.assertEqual([u["seq"] for u in updates], [1, 2, 3])
            self.assertTrue(all(len(u["data"]) < 200 for u in updates))
            # past COMPACT_UPDATES the updates are folded into a new snapshot
            with patch.object(collab, "COMPACT_UPDATES", 5):
                for i in range(3, 6):
                    step = bridge.client_update(state, "y" * (i + 1) + "x" * 200_000 + "\n")
                    state = step["state"]
                    collab.staging.edit_file(self.workspace, "/big.txt", "ws-a", self.alice,
                                             update=step["update"], doc_id=opened["docId"])
            row, updates = self._stored()
            self.assertNotEqual(row["snapshot"], snapshot_before["snapshot"])
            self.assertEqual(len(updates), 1)
            self.assertEqual(collab.staging.get_staged_text_if_any(1, "/big.txt"), "y" * 6 + "x" * 200_000 + "\n")

    def test_worker_restart_reloads_documents_from_snapshot_and_updates(self):
        fs = FakeVMFilesystem({"/r.py": "a\n"})
        bridge = collab.staging.bridge
        with patch("qnb.runtime.workspace", side_effect=fs.workspace):
            collab.staging.register_client(1, "ws-a", self.alice)
            opened = collab.staging.open_file(self.workspace, "/r.py", "ws-a", self.alice, include_doc=True)
            first = bridge.client_update(opened["docBase64"], "a\nb\n")
            collab.staging.edit_file(self.workspace, "/r.py", "ws-a", self.alice, update=first["update"], doc_id=opened["docId"])
            bridge.restart()  # the node worker died: it holds no documents any more
            second = bridge.client_update(first["state"], "a\nb\nc\n")
            res = collab.staging.edit_file(self.workspace, "/r.py", "ws-a", self.alice,
                                           update=second["update"], doc_id=opened["docId"])
            self.assertTrue(res["dirty"])
            self.assertEqual(collab.staging.get_staged_text_if_any(1, "/r.py"), "a\nb\nc\n")
            collab.staging.close_file(self.workspace, "/r.py", "ws-a")
            self.assertEqual(fs.files["/r.py"]["text"], "a\nb\nc\n")

    def test_edit_past_the_size_limit_is_refused_and_leaves_the_document_alone(self):
        fs = FakeVMFilesystem({"/l.txt": "abc\n", "/huge.txt": "z" * 3000})
        bridge = collab.staging.bridge
        with patch("qnb.runtime.workspace", side_effect=fs.workspace), patch.object(collab, "COLLAB_TEXT_LIMIT", 1000):
            q_b, _ = collab.staging.register_client(1, "ws-b", self.bob)
            collab.staging.register_client(1, "ws-a", self.alice)
            opened = collab.staging.open_file(self.workspace, "/l.txt", "ws-a", self.alice, include_doc=True)
            collab.staging.open_file(self.workspace, "/l.txt", "ws-b", self.bob)
            while not q_b.empty():
                q_b.get_nowait()
            big = bridge.client_update(opened["docBase64"], "abc\n" + "é" * 600)  # 1204 bytes
            with self.assertRaises(runtime.RequestError) as caught:
                collab.staging.edit_file(self.workspace, "/l.txt", "ws-a", self.alice, update=big["update"], doc_id=opened["docId"])
            self.assertEqual(caught.exception.status, 413)
            self.assertEqual(collab.staging.get_staged_text_if_any(1, "/l.txt"), "abc\n")
            self.assertTrue(q_b.empty())  # nothing relayed
            _, updates = self._stored()
            self.assertEqual(updates, [])
            # the tab keeps the refused edit queued; once the user shortens the text, the queued
            # updates (sent merged, i.e. the net change) fit and are accepted
            net = bridge.client_update(opened["docBase64"], "abc\n" + "é" * 100)
            res = collab.staging.edit_file(self.workspace, "/l.txt", "ws-a", self.alice,
                                           update=net["update"], doc_id=opened["docId"])
            self.assertTrue(res["dirty"])
            self.assertEqual(collab.staging.get_staged_text_if_any(1, "/l.txt"), "abc\n" + "é" * 100)
            # a file over the limit is not staged at all (the IDE opens it read-only instead)
            with self.assertRaises(runtime.RequestError) as caught:
                collab.staging.open_file(self.workspace, "/huge.txt", "ws-a", self.alice)
            self.assertEqual(caught.exception.status, 413)

    def test_update_with_missing_history_asks_the_client_to_reattach(self):
        fs = FakeVMFilesystem({"/h.py": "1\n"})
        bridge = collab.staging.bridge
        with patch("qnb.runtime.workspace", side_effect=fs.workspace):
            q_b, _ = collab.staging.register_client(1, "ws-b", self.bob)
            collab.staging.register_client(1, "ws-a", self.alice)
            opened = collab.staging.open_file(self.workspace, "/h.py", "ws-a", self.alice, include_doc=True)
            first = bridge.client_update(opened["docBase64"], "1\n2\n")  # never reaches the server
            second = bridge.client_update(first["state"], "1\n2\n3\n")
            while not q_b.empty():
                q_b.get_nowait()
            with self.assertRaises(runtime.RequestError) as caught:
                collab.staging.edit_file(self.workspace, "/h.py", "ws-a", self.alice, update=second["update"], doc_id=opened["docId"])
            self.assertEqual(caught.exception.status, collab.STALE_DOC_STATUS)
            self.assertTrue(q_b.empty())
            # after re-attaching, the client sends what the server lacks and both edits land
            collab.staging.edit_file(self.workspace, "/h.py", "ws-a", self.alice, update=first["update"], doc_id=opened["docId"])
            self.assertEqual(collab.staging.get_staged_text_if_any(1, "/h.py"), "1\n2\n3\n")

    def test_restart_recovery_writes_unsaved_staged_text_to_disk(self):
        fs = FakeVMFilesystem({"/u.py": "old\n", "/same.py": "same\n"})
        bridge = collab.staging.bridge
        with patch("qnb.runtime.workspace", side_effect=fs.workspace):
            collab.staging.register_client(1, "ws-a", self.alice)
            opened = collab.staging.open_file(self.workspace, "/u.py", "ws-a", self.alice, include_doc=True)
            collab.staging.open_file(self.workspace, "/same.py", "ws-a", self.alice)
            step = bridge.client_update(opened["docBase64"], "new\n")
            collab.staging.edit_file(self.workspace, "/u.py", "ws-a", self.alice, update=step["update"], doc_id=opened["docId"])
            collab.staging.reset_for_tests()  # crash: rooms and the worker are gone, the database is not
            self.assertEqual(collab.staging.recover_orphaned_staging(), 1)
            self.assertEqual(fs.files["/u.py"]["text"], "new\n")
            self.assertEqual(fs.files["/same.py"]["text"], "same\n")
            with store.database() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM staged_docs").fetchone()[0], 0)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM staged_doc_updates").fetchone()[0], 0)

    def test_a_client_whose_queue_overflowed_is_told_to_resync(self):
        q_a, _ = collab.staging.register_client(1, "ws-a", self.alice)
        self.assertFalse(collab.staging.take_overflow(1, "ws-a"))
        for i in range(300):
            collab.staging._broadcast(1, {"type": "stage_patch", "n": i})
        self.assertTrue(collab.staging.take_overflow(1, "ws-a"))
        self.assertFalse(collab.staging.take_overflow(1, "ws-a"))
        self.assertIsNotNone(q_a)

    def test_pointer_relay_validates_and_respects_subscriptions(self):
        drain = lambda q: [q.get_nowait() for _ in range(q.qsize())]
        q_a, _ = collab.staging.register_client(1, "ws-a", self.alice)
        q_b, _ = collab.staging.register_client(1, "ws-b", self.bob)
        q_c, _ = collab.staging.register_client(1, "ws-c", self.bob)
        drain(q_a), drain(q_b), drain(q_c)

        self.assertTrue(collab.staging.relay_pointer(1, "ws-a", self.alice, {
            "vx": 0.25, "vy": 1.7, "path": "/a.py", "line": 3, "col": 4, "ox": 2.25, "oy": -9999, "extra": "x"}))
        event = drain(q_b)[0]
        self.assertEqual(event, {"type": "pointer", "sessionId": "ws-a", "accountId": 1, "nickname": "alice",
                                 "handle": "", "vx": 0.25, "vy": 1.0, "path": "/a.py", "line": 3, "col": 4,
                                 "ox": 2.2, "oy": -4000.0})
        self.assertEqual(drain(q_a), [])  # never echoed to the sender

        # bad coordinates are dropped; a bad anchor keeps only the window position
        self.assertFalse(collab.staging.relay_pointer(1, "ws-a", self.alice, {"vx": "1", "vy": 0}))
        self.assertFalse(collab.staging.relay_pointer(1, "ws-a", self.alice, {"vx": float("nan"), "vy": 0}))
        collab.staging.relay_pointer(1, "ws-a", self.alice, {"vx": 0, "vy": 0, "path": "../etc", "line": 1, "col": 1})
        collab.staging.relay_pointer(1, "ws-a", self.alice, {"vx": 0, "vy": 0, "path": "/a.py", "line": 1})
        self.assertEqual([set(ev) - {"type", "sessionId", "accountId", "nickname", "handle"} for ev in drain(q_b)],
                         [{"vx", "vy"}, {"vx", "vy"}])

        # a client that turned pointers off gets none; hiding is relayed as its own event
        collab.staging.set_pointer_subscription(1, "ws-c", False)
        drain(q_c)
        collab.staging.relay_pointer(1, "ws-a", self.alice, {"hidden": True})
        self.assertEqual(drain(q_c), [])
        self.assertTrue(drain(q_b)[0]["hidden"])

        # pointers never push document events out of a slow client's queue
        for i in range(400):
            collab.staging.relay_pointer(1, "ws-a", self.alice, {"vx": 0.5, "vy": 0.5})
        self.assertEqual(q_b.qsize(), collab.POINTER_QUEUE_LIMIT)
        collab.staging.register_client(1, "ws-d", self.alice)
        self.assertEqual(q_b.qsize(), collab.POINTER_QUEUE_LIMIT + 1)
        self.assertEqual(drain(q_b)[-1]["type"], "workspace_clients")

    def test_connected_clients_hear_joins_and_leaves(self):
        def drain(q):
            events = []
            while not q.empty():
                events.append(q.get_nowait())
            return events

        def client_lists(events):
            return [sorted(c["sessionId"] for c in ev["collaborators"])
                    for ev in events if ev.get("type") == "workspace_clients"]

        q_a, snap_a = collab.staging.register_client(1, "ws-a", self.alice)
        self.assertEqual([c["sessionId"] for c in snap_a["collaborators"]], ["ws-a"])
        self.assertEqual(client_lists(drain(q_a)), [])

        # Bob joins later: Alice, already connected, must learn about him.
        q_b, snap_b = collab.staging.register_client(1, "ws-b", self.bob)
        self.assertEqual(sorted(c["sessionId"] for c in snap_b["collaborators"]), ["ws-a", "ws-b"])
        self.assertEqual(client_lists(drain(q_a)), [["ws-a", "ws-b"]])
        self.assertEqual(client_lists(drain(q_b)), [])

        # Bob leaves: Alice sees the count drop again.
        collab.staging.unregister_client(1, "ws-b")
        self.assertEqual(client_lists(drain(q_a)), [["ws-a"]])

    def test_fs_mutations_broadcast_and_migrate_staged_files(self):
        fs = FakeVMFilesystem({"/dir/app.py": "print(1)\n"})
        with patch("qnb.runtime.workspace", side_effect=fs.workspace):
            q_a, _ = collab.staging.register_client(1, "ws-a", self.alice)
            collab.staging.open_file(self.workspace, "/dir/app.py", "ws-a", self.alice)
            collab.staging.edit_file(self.workspace, "/dir/app.py", "ws-a", self.alice, new_text="print(99)\n")

            # Rename folder moves staged path cleanly and broadcasts fs_event
            collab.staging.mutate_fs(self.workspace, self.alice, "mkdir", "/newdir")
            collab.staging.mutate_fs(self.workspace, self.alice, "rename", "/dir/app.py", target="/newdir/main.py")
            staged_paths = [s["path"] for s in collab.staging.list_staged(1)["stagedFiles"]]
            self.assertEqual(staged_paths, ["/newdir/main.py"])

            # Recursive delete removes folder and evicts staged entry + broadcasts
            collab.staging.mutate_fs(self.workspace, self.alice, "delete", "/newdir", recursive=True)
            self.assertEqual(collab.staging.list_staged(1)["stagedFiles"], [])
            self.assertNotIn("/newdir/main.py", fs.files)

            events = []
            while not q_a.empty():
                events.append(q_a.get_nowait()["type"])
            self.assertEqual(events.count("fs_event"), 3)

    @unittest.skipUnless(HAS_FLASK, "Flask required for HTTP /api/mcp and token tests")
    def test_mcp_server_live_coedit_and_zero_user_auto_save_unstage(self):
        from qnb.app import app

        fs = FakeVMFilesystem({"/demo.lean": "theorem t : True := by\n  sorry\n"})
        with patch("qnb.runtime.workspace", side_effect=fs.workspace):
            client = app.test_client()
            with store.database() as db:
                acc = db.execute("SELECT * FROM accounts WHERE id = 1").fetchone()
            tok = store.create_mcp_token(acc["id"], "CLI Test")["token"]
            headers = {"Authorization": f"Bearer {tok}", "X-QNB-MCP-Session": "mcp-cli-1"}

            # 1) Browser user Alice has /demo.lean open -> MCP edits the shared document and stays staged
            q_a, _ = collab.staging.register_client(1, "ws-a", self.alice)
            collab.staging.open_file(self.workspace, "/demo.lean", "ws-a", self.alice)

            rpc_edit = client.post("/api/mcp", headers=headers, json={
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {
                    "name": "qnb_edit_staged_file",
                    "arguments": {"path": "/demo.lean", "old_text": "sorry", "new_text": "trivial"},
                },
            })
            self.assertEqual(rpc_edit.status_code, 200)
            payload = json.loads(rpc_edit.get_json()["result"]["content"][0]["text"])
            self.assertEqual(payload["text"], "theorem t : True := by\n  trivial\n")
            self.assertTrue(payload["dirty"])
            self.assertFalse(payload["unstaged"])
            # Disk unchanged while Alice has it open
            self.assertEqual(fs.files["/demo.lean"]["text"], "theorem t : True := by\n  sorry\n")

            # Alice closes tab -> 0 users -> auto-saves MCP's edit to disk & unstages
            collab.staging.unregister_client(1, "ws-a")
            self.assertEqual(fs.files["/demo.lean"]["text"], "theorem t : True := by\n  trivial\n")
            self.assertEqual(collab.staging.list_staged(1)["stagedFiles"], [])

            # 2) With 0 active users on /demo.lean, MCP edit auto-saves and unstages immediately!
            rpc_edit2 = client.post("/api/mcp", headers=headers, json={
                "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                "params": {
                    "name": "qnb_edit_staged_file",
                    "arguments": {"path": "/demo.lean", "old_text": "trivial", "new_text": "exact True.intro"},
                },
            })
            self.assertEqual(rpc_edit2.status_code, 200)
            payload2 = json.loads(rpc_edit2.get_json()["result"]["content"][0]["text"])
            self.assertTrue(payload2["autoSaved"])
            self.assertTrue(payload2["unstaged"])
            self.assertEqual(fs.files["/demo.lean"]["text"], "theorem t : True := by\n  exact True.intro\n")
            self.assertEqual(collab.staging.list_staged(1)["stagedFiles"], [])
            self.assertIsNotNone(q_a)

    @unittest.skipUnless(HAS_FLASK, "Flask required for HTTP /mcp and SSE tests")
    def test_always_on_streamable_http_and_sse_mcp_endpoints(self):
        import time as _time
        from qnb import mcp_server
        from qnb.app import app

        fs = FakeVMFilesystem({"/AlwaysOn.lean": "def x := 1\n"})
        with patch("qnb.runtime.workspace", side_effect=fs.workspace):
            client = app.test_client()
            health = client.get("/mcp/health")
            self.assertEqual(health.status_code, 200)
            hjson = health.get_json()
            self.assertTrue(hjson["ok"])
            self.assertEqual(hjson["mode"], "always-on")
            self.assertIn("streamable-http", hjson["transports"])

            unauth = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
            self.assertEqual(unauth.status_code, 401)
            self.assertIn("Bearer", unauth.headers.get("WWW-Authenticate", ""))

            with store.database() as db:
                acc = db.execute("SELECT * FROM accounts WHERE id = 1").fetchone()
            tok = store.create_mcp_token(acc["id"], "AlwaysOn CLI")["token"]
            auth_headers = {"Authorization": f"Bearer {tok}"}

            # 1) Streamable HTTP initialize + notification + keep_staged edit + DELETE release -> 0-user auto-save
            init_resp = client.post(
                "/mcp",
                headers=auth_headers,
                json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
            )
            self.assertEqual(init_resp.status_code, 200)
            sid = init_resp.headers.get("Mcp-Session-Id")
            self.assertTrue(sid)
            self.assertEqual(init_resp.get_json()["result"]["protocolVersion"], "2025-03-26")

            notif_resp = client.post(
                "/mcp",
                headers={**auth_headers, "Mcp-Session-Id": sid},
                json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            )
            self.assertEqual(notif_resp.status_code, 202)

            edit_resp = client.post(
                "/mcp",
                headers={**auth_headers, "Mcp-Session-Id": sid},
                json={
                    "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                    "params": {
                        "name": "qnb_edit_staged_file",
                        "arguments": {"path": "/AlwaysOn.lean", "old_text": "1", "new_text": "77", "keep_staged": True},
                    },
                },
            )
            self.assertEqual(edit_resp.status_code, 200)
            p1 = json.loads(edit_resp.get_json()["result"]["content"][0]["text"])
            self.assertTrue(p1["dirty"])
            self.assertFalse(p1["unstaged"])
            self.assertEqual(fs.files["/AlwaysOn.lean"]["text"], "def x := 1\n")

            del_resp = client.delete("/mcp", headers={**auth_headers, "Mcp-Session-Id": sid})
            self.assertEqual(del_resp.status_code, 200)
            self.assertTrue(del_resp.get_json()["released"])
            self.assertEqual(fs.files["/AlwaysOn.lean"]["text"], "def x := 77\n")
            self.assertEqual(collab.staging.list_staged(1)["stagedFiles"], [])

            # 2) Abandoned keep_staged session is reaped by hub.reap_expired -> 0-user auto-save & unstage
            idle_sid = "mcp-idle-reap-test"
            idle_edit = client.post(
                "/mcp",
                headers={**auth_headers, "Mcp-Session-Id": idle_sid},
                json={
                    "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                    "params": {
                        "name": "qnb_edit_staged_file",
                        "arguments": {"path": "/AlwaysOn.lean", "old_text": "77", "new_text": "88", "keep_staged": True},
                    },
                },
            )
            self.assertEqual(idle_edit.status_code, 200)
            self.assertEqual(fs.files["/AlwaysOn.lean"]["text"], "def x := 77\n")
            reaped = mcp_server.hub.reap_expired(now=_time.monotonic() + 9999)
            self.assertIn(idle_sid, reaped)
            self.assertEqual(fs.files["/AlwaysOn.lean"]["text"], "def x := 88\n")
            self.assertEqual(collab.staging.list_staged(1)["stagedFiles"], [])

            # 3) Legacy /mcp/messages endpoint accepts ?token= + ?sessionId= query params cleanly
            msg_resp = client.post(
                f"/mcp/messages?sessionId=mcp-msg-test&token={tok}",
                json={
                    "jsonrpc": "2.0", "id": 4, "method": "tools/call",
                    "params": {
                        "name": "qnb_edit_staged_file",
                        "arguments": {"path": "/AlwaysOn.lean", "old_text": "88", "new_text": "99"},
                    },
                },
            )
            self.assertEqual(msg_resp.status_code, 200)
            p3 = json.loads(msg_resp.get_json()["result"]["content"][0]["text"])
            self.assertTrue(p3["autoSaved"])
            self.assertEqual(fs.files["/AlwaysOn.lean"]["text"], "def x := 99\n")
            mcp_server.hub.close_session("mcp-msg-test")


if __name__ == "__main__":
    unittest.main()
