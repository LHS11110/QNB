"""Git panel and workspace search, running the real bash programs against a temporary /workspace."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from qnb import gitops, wsearch
from qnb.runtime import RequestError

HAS_TOOLS = all(shutil.which(tool) for tool in ("bash", "git", "grep", "find", "base64"))


def fake_vm(vm_id, request):
    """What the VM runner does for a bash program: run it and return at most 64 KiB of output."""
    proc = subprocess.run(["bash", "--noprofile", "--norc", "-c", request["code"]], capture_output=True,
                          text=True, timeout=60, env={"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/tmp")})
    output = proc.stdout + proc.stderr
    return {"exitCode": proc.returncode, "output": output[:65536], "timedOut": False,
            "truncated": len(output) > 65536}


@unittest.skipUnless(HAS_TOOLS, "needs bash, git, grep, find and base64")
class GitPanelTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name) / "workspace"
        self.ws.mkdir()
        self.home = Path(self.tmp.name) / "home"
        for target in (patch.object(gitops, "WORKSPACE", str(self.ws)), patch.object(wsearch, "WORKSPACE", str(self.ws)),
                       patch("qnb.runtime.vm", side_effect=fake_vm),
                       patch.object(gitops, "identity", lambda i, n, e: (str(self.home), "앨리스", "alice@example.test"))):
            target.start()
            self.addCleanup(target.stop)
        self.addCleanup(self.tmp.cleanup)
        self.actor = {"id": 1, "name": "앨리스", "email": "alice@example.test"}

    def git(self, *args, cwd=None):
        return subprocess.run(["git", *args], cwd=cwd or self.ws, capture_output=True, text=True, check=True).stdout

    def test_full_cycle_init_stage_commit_log_show_discard(self):
        self.assertEqual(gitops.repositories(1)["repos"], [])
        (self.ws / "a.py").write_text("print(1)\n")
        (self.ws / "dir with space").mkdir()
        (self.ws / "dir with space" / "b'c.txt").write_text("hello\n")
        state = gitops.init(1, "/")
        self.assertEqual(state["repo"], "/")
        self.assertIsNone(state["head"])
        self.assertEqual(sorted(e["path"] for e in state["untracked"]), ["/a.py", "/dir with space/b'c.txt"])
        self.assertEqual(gitops.repositories(1)["repos"], ["/"])

        with self.assertRaises(RequestError):
            gitops.commit(1, "/", self.actor, "nothing staged")
        state = gitops.stage(1, "/", ["/a.py"])
        self.assertEqual([(e["path"], e["code"]) for e in state["staged"]], [("/a.py", "A")])
        state = gitops.unstage(1, "/", ["/a.py"])  # before the first commit: rm --cached
        self.assertEqual(state["staged"], [])
        state = gitops.commit(1, "/", self.actor, "첫 커밋\n\n본문", stage_all=True)
        self.assertEqual(state["head"]["subject"], "첫 커밋")
        self.assertEqual(state["staged"] + state["changed"] + state["untracked"], [])
        self.assertEqual(self.git("log", "-1", "--format=%an <%ae>").strip(), "앨리스 <alice@example.test>")

        (self.ws / "a.py").write_text("print(2)\n")
        (self.ws / "new.md").write_text("# n\n")
        state = gitops.status(1, "/")
        self.assertEqual([(e["path"], e["code"]) for e in state["changed"]], [("/a.py", "M")])
        self.assertEqual([e["path"] for e in state["untracked"]], ["/new.md"])
        diff = gitops.diff(1, "/", "/a.py")["diff"]
        self.assertIn("-print(1)", diff)
        self.assertIn("+print(2)", diff)
        self.assertIn("+# n", gitops.diff(1, "/", "/new.md", untracked=True)["diff"])

        gitops.stage(1, "/", ["/a.py"])
        self.assertIn("+print(2)", gitops.diff(1, "/", "/a.py", staged=True)["diff"])
        state = gitops.commit(1, "/", self.actor, "두 번째")
        state = gitops.commit(1, "/", self.actor, "두 번째 (수정)", amend=True)
        history = gitops.log(1, "/")["commits"]
        self.assertEqual([c["subject"] for c in history], ["두 번째 (수정)", "첫 커밋"])
        detail = gitops.show(1, "/", history[0]["sha"])
        self.assertEqual(detail["files"], [{"code": "M", "path": "/a.py", "rel": "a.py"}])
        self.assertIn("+print(2)", detail["patch"])

        (self.ws / "a.py").write_text("broken\n")
        gitops.discard(1, "/", ["/a.py"])
        self.assertEqual((self.ws / "a.py").read_text(), "print(2)\n")
        gitops.discard(1, "/", ["/new.md"], untracked=True)
        self.assertFalse((self.ws / "new.md").exists())

        state = gitops.checkout(1, "/", "feature/x", create=True)
        self.assertEqual(state["branch"], "feature/x")
        self.assertEqual(sorted(gitops.branches(1, "/")["branches"])[0], "feature/x")
        self.assertEqual(gitops.branches(1, "/")["current"], "feature/x")

    def test_nested_repository_and_paths_outside_it(self):
        repo = self.ws / "github" / "proj"
        repo.mkdir(parents=True)
        self.git("init", "-q", cwd=repo)
        (repo / "x.txt").write_text("x\n")
        self.assertEqual(gitops.repositories(1)["repos"], ["/github/proj"])
        state = gitops.status(1, "/github/proj")
        self.assertEqual([e["path"] for e in state["untracked"]], ["/github/proj/x.txt"])
        with self.assertRaises(RequestError):
            gitops.stage(1, "/github/proj", ["/elsewhere.txt"])
        with self.assertRaises(RequestError):
            gitops.stage(1, "/github/proj", ["/github/proj/.git/config"])
        with self.assertRaises(RequestError):
            gitops.status(1, "/github")  # not a repository
        with self.assertRaises(RequestError):
            gitops.status(1, "/../etc")

    def test_hostile_input_is_never_shell_syntax(self):
        gitops.init(1, "/")
        evil = "$(touch pwned)`touch pwned2`; touch pwned3 '\" -rf"
        (self.ws / "f.txt").write_text("1\n")
        gitops.stage(1, "/", ["/f.txt"])
        gitops.commit(1, "/", self.actor, evil)
        self.assertEqual(gitops.log(1, "/")["commits"][0]["subject"], evil)
        for name in ("pwned", "pwned2", "pwned3"):
            self.assertFalse((self.ws / name).exists())
        for bad in ("-f", "--force", "a..b", "x.lock", "/abs", "a b", "bad\nname"):
            with self.assertRaises(RequestError, msg=bad):
                gitops.checkout(1, "/", bad, create=True)
        with self.assertRaises(RequestError):
            gitops.show(1, "/", "HEAD; rm -rf /")
        with self.assertRaises(RequestError):
            gitops.sync(1, "/", self.actor, "reset")

    def test_push_publishes_branch_then_pull_and_fetch(self):
        remote = Path(self.tmp.name) / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
        gitops.init(1, "/")
        self.git("remote", "add", "origin", str(remote))
        (self.ws / "r.txt").write_text("1\n")
        gitops.commit(1, "/", self.actor, "c1", stage_all=True)
        state = gitops.sync(1, "/", self.actor, "push")  # no upstream yet: push -u origin HEAD
        self.assertTrue(state["upstream"].startswith("origin/"))
        self.assertEqual(state["ahead"], 0)
        # someone else pushes; fetch shows it, pull fast-forwards
        other = Path(self.tmp.name) / "other"
        subprocess.run(["git", "clone", "-q", str(remote), str(other)], check=True)
        (other / "r.txt").write_text("2\n")
        self.git("-c", "user.name=b", "-c", "user.email=b@x", "commit", "-qam", "c2", cwd=other)
        self.git("push", "-q", cwd=other)
        self.assertEqual(gitops.sync(1, "/", self.actor, "fetch")["behind"], 1)
        self.assertEqual(gitops.sync(1, "/", self.actor, "pull")["behind"], 0)
        self.assertEqual((self.ws / "r.txt").read_text(), "2\n")

    def test_parse_status_rename_and_conflict(self):
        raw = "## main...origin/main [ahead 2, behind 1]\0R  new.py\0old.py\0UU both.txt\0 M mod.txt\0MM twice.txt\0?? u.txt\0"
        state = gitops.parse_status(raw, "/repo")
        self.assertEqual((state["branch"], state["upstream"], state["ahead"], state["behind"]), ("main", "origin/main", 2, 1))
        self.assertEqual(state["staged"], [{"path": "/repo/new.py", "rel": "new.py", "from": "old.py", "code": "R"},
                                           {"path": "/repo/twice.txt", "rel": "twice.txt", "code": "M"}])
        self.assertEqual([e["path"] for e in state["changed"]], ["/repo/mod.txt", "/repo/twice.txt"])
        self.assertEqual([(e["path"], e["code"]) for e in state["conflicts"]], [("/repo/both.txt", "UU")])
        self.assertEqual([e["path"] for e in state["untracked"]], ["/repo/u.txt"])


@unittest.skipUnless(HAS_TOOLS, "needs bash, git, grep, find and base64")
class WorkspaceSearchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name) / "workspace"
        (self.ws / "src").mkdir(parents=True)
        (self.ws / "node_modules" / "pkg").mkdir(parents=True)
        (self.ws / "src" / "main.py").write_text("def hello():\n    return 'Hello 한글 hello'\n# helloWorld\n")
        (self.ws / "src" / "notes.md").write_text("say hello\n😀 hello\n")
        (self.ws / "odd: name.txt").write_text("colon hello\n")
        (self.ws / "node_modules" / "pkg" / "index.js").write_text("hello\n")
        (self.ws / "bin.dat").write_bytes(b"\0hello\0")
        for target in (patch.object(wsearch, "WORKSPACE", str(self.ws)), patch("qnb.runtime.vm", side_effect=fake_vm)):
            target.start()
            self.addCleanup(target.stop)
        self.addCleanup(self.tmp.cleanup)

    def test_content_search_groups_lines_and_skips_noise(self):
        result = wsearch.grep(1, "hello")
        files = {r["path"]: r["matches"] for r in result["results"]}
        self.assertEqual(sorted(files), ["/odd: name.txt", "/src/main.py", "/src/notes.md"])
        self.assertEqual([m["line"] for m in files["/src/main.py"]], [1, 2, 3])
        second = files["/src/main.py"][1]
        self.assertEqual((second["col"], second["length"]), (12, 5))  # case-insensitive: "Hello"
        self.assertEqual(files["/odd: name.txt"][0]["text"], "colon hello")

    def test_case_word_regex_include_and_folder(self):
        self.assertEqual(wsearch.grep(1, "Hello", case=True)["matchCount"], 1)
        word = wsearch.grep(1, "hello", word=True)
        self.assertNotIn(3, [m["line"] for r in word["results"] if r["path"] == "/src/main.py" for m in r["matches"]])
        regex = wsearch.grep(1, r"^def \w+", regex=True)
        self.assertEqual([(r["path"], r["matches"][0]["length"]) for r in regex["results"]], [("/src/main.py", 9)])
        only_md = wsearch.grep(1, "hello", include="*.md")
        self.assertEqual([r["path"] for r in only_md["results"]], ["/src/notes.md"])
        in_src = wsearch.grep(1, "hello", folder="/src")
        self.assertTrue(all(r["path"].startswith("/src/") for r in in_src["results"]))
        korean = wsearch.grep(1, "한글")["results"][0]["matches"][0]
        self.assertEqual((korean["col"], korean["length"]), (18, 2))
        # columns count UTF-16 units like the editor: the emoji takes two
        emoji = [r for r in wsearch.grep(1, "hello")["results"] if r["path"] == "/src/notes.md"][0]["matches"]
        self.assertEqual([(m["line"], m["col"]) for m in emoji], [(1, 4), (2, 3)])

    def test_file_name_search(self):
        self.assertEqual(wsearch.find_files(1, "MAIN")["files"], ["/src/main.py"])
        self.assertEqual(wsearch.find_files(1, "src/n")["files"], ["/src/notes.md"])
        self.assertEqual(wsearch.find_files(1, "index")["files"], [])  # node_modules is skipped
        self.assertEqual(wsearch.find_files(1, "*")["files"], [])  # glob characters are literal

    def test_rejects_bad_input_and_never_runs_it(self):
        for bad in ("", "   ", "a\nb", "x" * 201):
            with self.assertRaises(RequestError):
                wsearch.grep(1, bad)
        with self.assertRaises(RequestError):
            wsearch.grep(1, "x", include="*.py; rm -rf /")
        with self.assertRaises(RequestError):
            wsearch.grep(1, "x", folder="/../..")
        wsearch.grep(1, "$(touch pwned)")
        wsearch.find_files(1, "'; touch pwned2; '")
        self.assertFalse((self.ws / "pwned").exists())
        self.assertFalse((self.ws / "pwned2").exists())
        with self.assertRaises(RequestError):
            wsearch.grep(1, "(unclosed", regex=True)


if __name__ == "__main__":
    unittest.main()
