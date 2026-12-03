import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from qnb import mcp_pairing
from qnb.mcp_pairing import PairingError


class PairingStoreTests(unittest.TestCase):
    def test_code_format_and_single_use(self):
        store = mcp_pairing.PairingStore()
        issued = store.issue(7, 7)
        self.assertRegex(issued["code"], r"^[A-HJ-NP-Z2-9]{4}-[A-HJ-NP-Z2-9]{4}$")
        entry = store.redeem(issued["code"].lower().replace("-", " "), "ip")
        self.assertEqual(entry["account_id"], 7)
        with self.assertRaises(PairingError):
            store.redeem(issued["code"], "ip")

    def test_expiry(self):
        store = mcp_pairing.PairingStore(ttl=0.01)
        issued = store.issue(7, 7)
        time.sleep(0.03)
        with self.assertRaises(PairingError):
            store.redeem(issued["code"], "ip")

    def test_failed_attempts_are_rate_limited_per_client(self):
        store = mcp_pairing.PairingStore()
        good = store.issue(7, 7)["code"]
        for _ in range(mcp_pairing.MAX_FAILURES_PER_CLIENT):
            with self.assertRaises(PairingError) as ctx:
                store.redeem("AAAA-AAAA", "attacker")
            self.assertEqual(ctx.exception.status, 404)
        with self.assertRaises(PairingError) as ctx:
            store.redeem(good, "attacker")           # even a valid code is refused while blocked
        self.assertEqual(ctx.exception.status, 429)
        self.assertEqual(store.redeem(good, "someone-else")["account_id"], 7)

    def test_pending_codes_per_account_are_bounded(self):
        store = mcp_pairing.PairingStore()
        codes = [store.issue(7, 7)["code"] for _ in range(mcp_pairing.MAX_PENDING_PER_ACCOUNT + 2)]
        with self.assertRaises(PairingError):
            store.redeem(codes[0], "ip")
        self.assertEqual(store.redeem(codes[-1], "ip")["account_id"], 7)

    def test_host_label_is_sanitized(self):
        self.assertEqual(mcp_pairing.host_label("my-laptop.local"), "터미널 자동 등록 · my-laptop.local")
        self.assertEqual(mcp_pairing.host_label('$(rm -rf ~)"'), "터미널 자동 등록 · rm -rf")
        self.assertEqual(mcp_pairing.host_label(None), "터미널 자동 등록")


class InstallScriptTests(unittest.TestCase):
    def test_origin_must_be_plain(self):
        self.assertIn('ORIGIN="https://qnb.example"', mcp_pairing.install_script("https://qnb.example"))
        for bad in ('https://x"; rm -rf ~; "', "https://x/$(id)", "javascript:alert(1)", ""):
            with self.assertRaises(PairingError):
                mcp_pairing.install_script(bad)

    @unittest.skipUnless(shutil.which("sh"), "needs sh")
    def test_script_parses_in_posix_shells(self):
        script = mcp_pairing.install_script("https://qnb.example")
        for shell in ("sh", "dash", "bash"):
            if shutil.which(shell):
                result = subprocess.run([shell, "-n"], input=script, text=True, capture_output=True)
                self.assertEqual(result.returncode, 0, f"{shell}: {result.stderr}")

    def test_script_without_code_or_clis_changes_nothing(self):
        script = mcp_pairing.install_script("https://qnb.example")
        sh = shutil.which("sh")
        with tempfile.TemporaryDirectory() as tmp:
            env = {"PATH": "/usr/bin:/bin", "HOME": tmp}
            no_code = subprocess.run([sh, "-s"], input=script, text=True, capture_output=True, env=env)
            self.assertNotEqual(no_code.returncode, 0)
            self.assertIn("등록 코드가 필요합니다", no_code.stderr)
            bin_dir = Path(tmp) / "bin"
            bin_dir.mkdir()
            os.symlink(shutil.which("curl") or "/usr/bin/curl", bin_dir / "curl")
            for tool in ("sed", "grep", "tr", "cut", "hostname", "printf"):
                if shutil.which(tool):
                    os.symlink(shutil.which(tool), bin_dir / tool)
            none = subprocess.run([sh, "-s", "--", "ABCD-EFGH"], input=script, text=True, capture_output=True,
                                  env={"PATH": str(bin_dir), "HOME": tmp})
            self.assertEqual(none.returncode, 1)
            self.assertIn("찾지 못했습니다", none.stdout)
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), ["bin"])

    @unittest.skipUnless(shutil.which("sh") and shutil.which("python3"), "needs sh and python3")
    def test_codex_gets_static_authorization_header(self):
        """Codex must not depend on an environment variable that agents started elsewhere lack."""
        script = mcp_pairing.install_script("https://qnb.example")
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            bin_dir = home / "bin"
            bin_dir.mkdir()
            for tool in ("sed", "grep", "tr", "cut", "hostname", "chmod", "python3"):
                if shutil.which(tool):
                    os.symlink(shutil.which(tool), bin_dir / tool)
            (bin_dir / "curl").write_text(
                '#!/bin/sh\nprintf \'{"token": "qnb_mcp_TESTtoken_123", "label": "x"}\'\n')
            # Minimal stand-in for `codex mcp add/get/remove` working on $CODEX_HOME/config.toml.
            (bin_dir / "codex").write_text("#!" + sys.executable + """
import os, sys
path = os.path.join(os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex"), "config.toml")
args = sys.argv[1:]
text = open(path).read() if os.path.exists(path) else ""
if args[:2] == ["mcp", "add"]:
    assert "--bearer-token-env-var" not in args
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "w").write(text + "\\n[mcp_servers.%s]\\nurl = \\"%s\\"\\n" % (args[2], args[args.index("--url") + 1]))
elif args[:2] == ["mcp", "remove"]:
    keep, out = True, []
    for line in text.splitlines(True):
        if line.startswith("["):
            keep = line.split("]")[0] not in ("[mcp_servers." + args[2], "[mcp_servers." + args[2] + ".http_headers")
        if keep:
            out.append(line)
    open(path, "w").write("".join(out))
elif args[:2] == ["mcp", "get"]:
    if "[mcp_servers.%s.http_headers]" % args[2] in text and 'Authorization = "Bearer ' in text:
        print("  http_headers: Authorization=*****")
""")
            for shim in ("curl", "codex"):
                (bin_dir / shim).chmod(0o755)
            config = home / ".codex" / "config.toml"
            config.parent.mkdir()
            config.write_text('model = "x"\n')
            env = {"PATH": str(bin_dir), "HOME": tmp, "SHELL": "/bin/bash"}
            for _ in range(2):  # re-registering replaces the entry instead of duplicating it
                result = subprocess.run([shutil.which("sh"), "-s", "--", "ABCD-EFGH", "--yes"], input=script,
                                        text=True, capture_output=True, env=env)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("등록 완료: Codex", result.stdout)
            text = config.read_text()
            self.assertEqual(text.count("[mcp_servers.qnb]"), 1)
            self.assertEqual(text.count("[mcp_servers.qnb.http_headers]"), 1)
            self.assertIn('Authorization = "Bearer qnb_mcp_TESTtoken_123"', text)
            self.assertNotIn("bearer_token_env_var", text)
            self.assertEqual(config.stat().st_mode & 0o777, 0o600)
            self.assertFalse((home / ".bashrc").exists())
            self.assertFalse((home / ".config").exists())


if __name__ == "__main__":
    unittest.main()
