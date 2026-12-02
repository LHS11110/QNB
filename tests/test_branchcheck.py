import unittest

from qnb import branchcheck

try:
    import z3  # noqa: F401
except ImportError:  # pragma: no cover - the image installs z3-solver
    z3 = None


def by_line(items):
    return {item["line"]: item for item in items}


def values(witness):
    return {p["name"]: p["value"] for p in witness["params"]}


@unittest.skipIf(z3 is None, "z3-solver is required for branch analysis")
class PythonBranchTests(unittest.TestCase):
    SOURCE = """
def classify(n: int, xs: list[int]):
    if n > 10:
        if n < 5:
            return "impossible"
        label = "big"
    elif n > 10:
        label = "dead"
    else:
        label = "small"
    total = 0
    for i in range(n):
        total += i
    while total > 100:
        total -= 7
    j = 0
    while j != 10:
        j += 2
    k = 0
    while k < len(xs):
        if xs[k] < 0:
            break
        k += 1
    q = 100 // (n - 3)
    if total > 100:
        return -1
    return xs[n]
"""

    @classmethod
    def setUpClass(cls):
        cls.result = branchcheck.analyze(cls.SOURCE, "python", "/p/a.py")
        cls.fn = cls.result["functions"][0]
        cls.branches = by_line(cls.fn["branches"])
        cls.loops = by_line(cls.fn["loops"])

    def test_both_sides_come_with_witness_inputs(self):
        b = self.branches[3]
        self.assertEqual(b["verdict"], "both")
        self.assertGreater(int(values(b["trueWitness"])["n"]), 10)
        self.assertLessEqual(int(values(b["falseWitness"])["n"]), 10)

    def test_contradictions_and_repeated_elif_are_never_true(self):
        self.assertEqual(self.branches[4]["verdict"], "never")   # n > 10 and n < 5
        self.assertIsNone(self.branches[4]["trueWitness"])
        self.assertEqual(self.branches[4]["thenSpan"], [5, 5])
        self.assertEqual(self.branches[7]["verdict"], "never")   # elif repeats the if
        self.assertEqual(self.branches[7]["kind"], "elif")

    def test_facts_established_by_loops_carry_over(self):
        # the while loop only ends once total <= 100
        self.assertEqual(self.branches[25]["verdict"], "never")
        self.assertEqual(self.loops[14]["ranking"], "total - 100")

    def test_loop_counts_ranking_and_witnesses(self):
        fixed = self.loops[17]
        self.assertEqual((fixed["minIterations"], fixed["maxIterations"]), (5, 5))
        self.assertFalse(fixed["canSkip"])
        ranged = self.loops[12]
        self.assertTrue(ranged["canSkip"] and ranged["canEnter"])
        self.assertEqual(ranged["terminates"], "ranking")
        self.assertEqual(ranged["ranking"], "n - i")
        self.assertLessEqual(int(values(ranged["skipWitness"])["n"]), 0)
        self.assertEqual(self.loops[20]["ranking"], "len(xs) - k")

    def test_division_by_zero_and_index_warnings(self):
        warnings = {(w["kind"], w["line"]): w for w in self.fn["warnings"]}
        self.assertEqual(values(warnings[("div0", 24)]["witness"])["n"], "3")
        self.assertNotIn(("index", 21), warnings)  # xs[k] is guarded by k < len(xs)
        self.assertIn(("index", 27), warnings)     # xs[n] is not

    def test_summary_counts(self):
        s = self.result["summary"]
        self.assertEqual((s["never"], s["both"], s["infinite"]), (3, 2, 0))
        self.assertEqual(self.result["solver"]["name"], "Z3")


@unittest.skipIf(z3 is None, "z3-solver is required for branch analysis")
class InfiniteLoopTests(unittest.TestCase):
    def test_python_state_that_repeats_is_an_infinite_loop(self):
        src = "def f(x: int):\n    while x > 5:\n        x = x\n    return x\n"
        loop = branchcheck.analyze(src, "python")["functions"][0]["loops"][0]
        self.assertEqual(loop["terminates"], "never")
        self.assertGreater(int(values(loop["infiniteWitness"])["x"]), 5)

    def test_rust_collatz_zero_never_reaches_one(self):
        src = """
fn collatz(mut n: u64) -> u32 {
    let mut steps = 0;
    while n != 1 {
        if n % 2 == 0 { n /= 2; } else { n = 3 * n + 1; }
        steps += 1;
    }
    steps
}
"""
        fn = branchcheck.analyze(src, "rust")["functions"][0]
        self.assertEqual(fn["params"][0]["nonneg"], True)
        loop = fn["loops"][0]
        self.assertEqual(loop["terminates"], "never")
        self.assertEqual(values(loop["infiniteWitness"]), {"n": "0"})

    def test_parity_invariant_shows_a_loop_never_exits(self):
        src = "class A { static void f() { int s = 0; for (int i = 0; i != 7; i += 2) { s++; } } }"
        loop = branchcheck.analyze(src, "java")["functions"][0]["loops"][0]
        self.assertEqual(loop["terminates"], "never")
        self.assertTrue(any("mod 2" in inv for inv in loop["invariants"]))


@unittest.skipIf(z3 is None, "z3-solver is required for branch analysis")
class BraceLanguageTests(unittest.TestCase):
    def test_cpp_binary_search_terminates_and_unsigned_is_nonnegative(self):
        src = r"""
#include <vector>
// if (x) { } in a comment
int search(const std::vector<int>& v, int target) {
    int lo = 0, hi = (int)v.size() - 1;
    while (lo <= hi) {
        int mid = lo + (hi - lo) / 2;
        if (v[mid] == target) return mid;
        else if (v[mid] < target) lo = mid + 1;
        else hi = mid - 1;
    }
    return -1;
}
int g(unsigned x) {
    if (x < 0) { return 1; }
    for (int i = 0; i < 10; i++) { if (i == 11) x = 0; }
    return 0;
}
"""
        result = branchcheck.analyze(src, "cpp")
        search, g = result["functions"]
        self.assertEqual(search["params"][0]["sort"], "array")
        self.assertEqual(search["loops"][0]["terminates"], "ranking")
        self.assertEqual(search["loops"][0]["ranking"], "hi - lo")
        self.assertEqual([b["verdict"] for b in search["branches"]], ["both", "both"])
        self.assertEqual(search["branches"][1]["kind"], "else if")
        self.assertEqual(by_line(g["branches"])[15]["verdict"], "never")
        self.assertEqual(by_line(g["branches"])[16]["verdict"], "never")
        loop = g["loops"][0]
        self.assertEqual((loop["minIterations"], loop["maxIterations"]), (10, 10))

    def test_java_array_literal_and_for_each(self):
        src = """
class M {
    static int grade(int score, boolean bonus) {
        if (bonus) score += 5;
        if (score >= 90 && score < 0) return -1;
        int[] arr = new int[]{1, 2, 3};
        int sum = 0;
        for (int a : arr) { sum += a; }
        if (sum != 6) { throw new IllegalStateException(); }
        return score / (sum - 6);
    }
}
"""
        fn = branchcheck.analyze(src, "java")["functions"][0]
        verdicts = {b["line"]: b["verdict"] for b in fn["branches"]}
        self.assertEqual(verdicts, {4: "both", 5: "never", 9: "never"})
        self.assertEqual(values(by_line(fn["branches"])[4]["trueWitness"])["bonus"], "true")
        loop = fn["loops"][0]
        self.assertEqual((loop["minIterations"], loop["maxIterations"]), (3, 3))
        self.assertEqual([w["kind"] for w in fn["warnings"]], ["div0"])

    def test_rust_ranges_slices_asserts_and_rust_literals(self):
        src = """
fn sum_to(v: &[i32], k: usize) -> i32 {
    let mut total = 0;
    for i in 0..k {
        total += v[i];
    }
    for x in v.iter() {
        if *x > 100 && *x < 50 { panic!("never"); }
    }
    assert!(total >= 0);
    let flag = k > 3;
    if flag && k == 2 { return -1; }
    total
}
"""
        fn = branchcheck.analyze(src, "rust")["functions"][0]
        self.assertEqual({b["line"]: b["verdict"] for b in fn["branches"]}, {8: "never", 12: "never"})
        self.assertEqual(by_line(fn["loops"])[4]["ranking"], "k - i")
        kinds = {w["kind"]: w for w in fn["warnings"]}
        self.assertEqual(set(kinds), {"index", "assert"})
        witness = values(kinds["index"]["witness"])
        self.assertTrue(witness["v"].startswith("&["))  # usable as a Rust argument for function debugging

    def test_javascript_without_semicolons(self):
        src = "function f(a, b) {\n  let x = a * 2\n  if (x % 2 === 1) return 1\n  while (b > 0) { b = b - 1 }\n  return a / b\n}\n"
        result = branchcheck.analyze(src, "javascript")
        fn = result["functions"][0]
        self.assertEqual(fn["branches"][0]["verdict"], "never")
        self.assertEqual(fn["loops"][0]["ranking"], "b")
        self.assertEqual(fn["warnings"][0]["kind"], "div0")
        self.assertIn("정수로 가정", result["model"])


@unittest.skipIf(z3 is None, "z3-solver is required for branch analysis")
class SideEffectTests(unittest.TestCase):
    def effects(self, src, language):
        fns = branchcheck.analyze(src, language)["functions"]
        return {fn["name"]: fn["sideEffects"] for fn in fns if fn["sideEffects"] is not None}

    def test_python_pure_mutation_io_and_propagation(self):
        src = """
import random
counter = 0
def pure(a: int, b: int) -> int:
    t = a + b
    return t * 2
def push(xs: list, v: int):
    xs.append(v)
def bump():
    global counter
    counter += 1
def roll() -> int:
    return random.randint(1, 6)
def say(x: int):
    print(x)
def caller(ys: list):
    push(ys, 3)
"""
        e = self.effects(src, "python")
        self.assertTrue(e["pure"]["pure"])
        self.assertEqual(e["push"]["kinds"], ["param"])
        self.assertEqual(e["bump"]["kinds"], ["global"])
        self.assertIn("nondet", e["roll"]["kinds"])
        self.assertIn("io", e["say"]["kinds"])
        via = [x for x in e["caller"]["effects"] if x["kind"] == "param"]
        self.assertEqual((via[0]["target"], via[0]["via"]), ("ys", ["push"]))

    def test_rust_and_cpp_reference_parameters(self):
        rust = self.effects("fn f(v: &mut Vec<i32>) { v.push(1); }\nfn g(v: &Vec<i32>) -> usize { v.len() }\n"
                            "fn h(x: i32) { println!(\"{}\", x); }\n", "rust")
        self.assertEqual(rust["f"]["kinds"], ["param"])
        self.assertTrue(rust["g"]["pure"])
        self.assertEqual(rust["h"]["kinds"], ["io"])
        cpp = self.effects("void inc(int& x) { x++; }\nint sq(const int& x) { return x * x; }\n"
                           "void byval(int x) { x = 3; }\n", "cpp")
        self.assertEqual(cpp["inc"]["kinds"], ["param"])
        self.assertTrue(cpp["sq"]["pure"])
        self.assertTrue(cpp["byval"]["pure"])  # assigning a by-value copy is not visible outside

    def test_java_fields_are_object_state(self):
        e = self.effects("class C { int n; void inc() { this.n += 1; } int get() { return n; } }", "java")
        self.assertEqual(e["inc"]["kinds"], ["field"])
        self.assertTrue(e["get"]["pure"])


class FrontendErrorTests(unittest.TestCase):
    @unittest.skipIf(z3 is None, "z3-solver is required for branch analysis")
    def test_rejects_unsupported_and_oversized_sources(self):
        with self.assertRaises(branchcheck.AnalysisError):
            branchcheck.analyze("theorem t : True := trivial", "lean4", "/a.lean")
        with self.assertRaises(branchcheck.AnalysisError):
            branchcheck.analyze("x = 1\n" * 20000, "python")
        with self.assertRaises(branchcheck.AnalysisError):
            branchcheck.analyze("def f(:\n", "python")

    def test_language_detection_by_extension(self):
        self.assertEqual(branchcheck.language_for(None, "/a/b.rs"), "rust")
        self.assertEqual(branchcheck.language_for("c", ""), "cpp")
        self.assertIsNone(branchcheck.language_for(None, "/a/b.lean"))


if __name__ == "__main__":
    unittest.main()
