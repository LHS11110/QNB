"""The examples under examples/ must keep saying what their comments claim."""

import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from qnb import branchcheck, verification

try:
    import z3  # noqa: F401
except ImportError:  # pragma: no cover
    z3 = None

ROOT = Path(__file__).resolve().parent.parent / "examples"
TAG = re.compile(r"\[z3: ([a-z0-9 ]+)\]")
# arith.py / bounds.rs headers: "#   clamp       clamp_spec   …" or "//   clamp_i64     clamp_rs_spec   …"
PAIR = re.compile(r"^(?:#|//)\s{3}(\w+)\s+(\w+_spec)\s")
COMMENTS = re.compile(r"/-.*?-/|--[^\n]*", re.S)
LEAN = os.environ.get("QNB_TEST_LEAN") or shutil.which("lean")


@unittest.skipIf(z3 is None, "z3-solver is required for branch analysis")
class Z3ExampleTests(unittest.TestCase):
    def test_every_tagged_line_gets_its_verdict_and_nothing_else_is_reported(self):
        files = sorted((ROOT / "z3").iterdir())
        self.assertGreaterEqual(len(files), 5)
        for path in files:
            source = path.read_text()
            result = branchcheck.analyze(source, None, str(path))
            found = {}
            for fn in result["functions"]:
                for b in fn["branches"]:
                    found.setdefault(b["line"], []).append(b["verdict"])
                for loop in fn["loops"]:
                    found.setdefault(loop["line"], []).append("loop " + loop["terminates"])
                for w in fn["warnings"]:
                    found.setdefault(w["line"], []).append("warn " + w["kind"])
            for number, line in enumerate(source.split("\n"), 1):
                tag = TAG.search(line)
                with self.subTest(file=path.name, line=number):
                    if tag:
                        self.assertIn(tag.group(1).strip(), found.get(number, []))
                    else:
                        self.assertEqual(found.get(number, []), [])


class VerificationExampleTests(unittest.TestCase):
    PAIRS = (("arith.py", "Arith.lean"), ("bounds.rs", "RustSpecs.lean"))

    def test_documented_pairs_exist_and_are_one_to_one(self):
        theorems = []
        for source_name, lean_name in self.PAIRS:
            source = (ROOT / "verification" / source_name).read_text()
            lean = (ROOT / "verification" / lean_name).read_text()
            names = {f["name"] for f in verification.functions_in(source, None, source_name)}
            pairs = [m.groups() for m in map(PAIR.match, source.split("\n")) if m]
            self.assertGreaterEqual(len(pairs), 3, source_name)
            for function, theorem in pairs:
                with self.subTest(function=function):
                    self.assertIn(function, names)
                    self.assertRegex(lean, rf"(?m)^theorem {theorem}\b")
                    self.assertNotRegex(COMMENTS.sub("", lean), r"\bsorry\b")
                    theorems.append(theorem)
        self.assertEqual(len(theorems), len(set(theorems)))  # no theorem serves two functions
        self.assertRegex(COMMENTS.sub("", (ROOT / "verification" / "Failing.lean").read_text()), r"\bsorry\b")

    @unittest.skipUnless(LEAN, "set QNB_TEST_LEAN to a Lean 4 binary to compile the examples")
    def test_lean_files_compile(self):
        for name, clean in (("Arith.lean", True), ("RustSpecs.lean", True), ("Failing.lean", False)):
            run = subprocess.run([LEAN, str(ROOT / "verification" / name)], capture_output=True, text=True, timeout=300)
            with self.subTest(file=name):
                self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                self.assertEqual("declaration uses 'sorry'" in run.stdout + run.stderr, not clean)


if __name__ == "__main__":
    unittest.main()
