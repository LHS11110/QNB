// node tests/js/tutorial.test.cjs — tutorial content integrity, multi-column files, diagnostic questions, and context checks.
const assert = require("node:assert/strict");
global.window = {};
global.document = {
  getElementById: () => null,
  addEventListener: () => {},
};
global.addEventListener = () => {};
require("../../qnb/static/tutorial-data.js");
require("../../qnb/static/tutorial.js");
const { languages } = window.QNBTutorialData;
const T = window.QNBTutorial;

const TARGETS = new Set([
  "run", "controls", "slider", "pipeline", "explain", "stack", "heap", "stdout", "structure",
  "graph-toggle", "goals", "lean-step", "lean-next", "cat-canvas", "cat-step", "cat-summary", "cat-next",
]);
const ids = new Set();
const files = new Set();

assert.deepEqual(
  languages.map((l) => l.id),
  ["python", "cpp", "java", "rust", "lean4", "category", "debugging", "verification"],
);

function findLineInText(text, at) {
  const [needle, nth] = Array.isArray(at) ? at : [at, 1];
  const lines = text.split("\n");
  let seen = 0;
  for (let i = 0; i < lines.length; i++) {
    if (lines[i].includes(needle) && ++seen === nth) return i + 1;
  }
  return null;
}

for (const lang of languages) {
  assert.ok(lang.chapters.length >= 5, `${lang.id} has at least five chapters`);
  for (const ch of lang.chapters) {
    assert.ok(!ids.has(ch.id) && !files.has(ch.file), `unique chapter ${ch.id}`);
    ids.add(ch.id);
    files.add(ch.file);
    assert.ok(ch.file.startsWith("/tutorials/"), ch.file);
    if (!["debugging", "verification"].includes(lang.id)) {
      assert.ok(ch.file.endsWith("." + lang.ext), ch.file);
    }
    assert.ok(ch.steps.length >= 3, `${ch.id} has at least 3 steps`);

    const fileMap = new Map([[ch.file, ch.code]]);
    for (const extra of ch.extraFiles || []) {
      assert.ok(extra.file.startsWith("/tutorials/"), `${ch.id} extra file path`);
      assert.ok(!files.has(extra.file), `unique extra file ${extra.file}`);
      files.add(extra.file);
      fileMap.set(extra.file, extra.code);
    }
    if (ch.columns) {
      assert.ok(ch.columns.length >= 2, `${ch.id} columns has at least 2 files`);
      for (const colPath of ch.columns) {
        assert.ok(fileMap.has(colPath), `${ch.id} column ${colPath} exists in chapter files`);
      }
    }

    ch.steps.forEach((step, i) => {
      assert.ok(step.title && step.text, `${ch.id} step ${i + 1} text`);
      assert.ok(step.bubbles?.length >= 1, `${ch.id} step ${i + 1} has bubbles`);
      for (const b of step.bubbles) {
        assert.ok(b.text, `${ch.id} bubble text`);
        if (b.at) {
          const targetFile = b.file || ch.file;
          const text = fileMap.get(targetFile);
          assert.ok(text != null, `${ch.id}: bubble file ${targetFile}`);
          assert.ok(findLineInText(text, b.at) !== null, `${ch.id} step ${i + 1}: bubble anchor ${JSON.stringify(b.at)} in ${targetFile}`);
        } else {
          const name = b.target || "";
          assert.ok(TARGETS.has(name) || name.startsWith("var:"), `${ch.id}: bubble target ${name}`);
        }
      }
      if (step.pane) assert.ok(["python", "lean", "category"].includes(step.pane));
      if (step.columns) {
        assert.ok(step.columns.length >= 2);
        for (const colPath of step.columns) assert.ok(fileMap.has(colPath));
      }
      if (step.task) {
        if (step.task.check) {
          assert.equal(typeof step.task.check, "function");
          const code = fileMap.get(step.runFile || ch.file);
          assert.notEqual(step.task.check(T.buildContext({ code })), true, `${ch.id} step ${i + 1} passes without a run`);
        }
        if (step.task.questions) {
          assert.ok(step.task.questions.length >= 1);
          const resolveLine = (at, file) => findLineInText(fileMap.get(file || ch.file), at);
          // Empty answers must fail
          assert.equal(T.evaluateQuestions(step.task.questions, {}, resolveLine).ok, false, `${ch.id} step ${i + 1} empty quiz passes`);
          const goodAnswers = {};
          for (const q of step.task.questions) {
            if (q.kind === "line") {
              const ln = resolveLine(q.at, q.file);
              assert.ok(ln >= 1, `${ch.id} step ${i + 1} question ${q.id} line anchor`);
              goodAnswers[q.id] = ln;
            } else if (q.kind === "text") {
              assert.ok(q.accept?.length >= 1, `${ch.id} step ${i + 1} question ${q.id} accept`);
              goodAnswers[q.id] = q.accept[0];
            } else if (q.kind === "choice") {
              assert.ok(Number.isInteger(q.answer) && q.answer >= 0 && q.answer < q.options.length);
              goodAnswers[q.id] = q.answer;
            }
          }
          assert.equal(T.evaluateQuestions(step.task.questions, goodAnswers, resolveLine).ok, true, `${ch.id} step ${i + 1} good answers pass`);
        }
        if (step.task.solution) {
          const sol = step.task.solution;
          const patches = Array.isArray(sol[0])
            ? sol.map(([find, replace]) => ({ file: ch.file, find, replace }))
            : Array.isArray(sol)
              ? [{ file: ch.file, find: sol[0], replace: sol[1] }]
              : [{ file: sol.file || ch.file, find: sol.find, replace: sol.replace }];
          for (const p of patches) {
            const cur = fileMap.get(p.file);
            assert.ok(cur && cur.includes(p.find), `${ch.id} step ${i + 1}: solution target missing in ${p.file}`);
            fileMap.set(p.file, cur.replace(p.find, p.replace));
          }
        }
      }
    });
    assert.ok(ch.steps.some((s) => s.task?.solution), `${ch.id} ends with a hands-on task`);
  }
}

// buildContext reads tracer values, stderr, lastError, signal, and freshness
const step = {
  event: "exception", line: 3, signal: "SIGSEGV", error: "SIGSEGV",
  stack: [
    { func: "main", locals: { total: { kind: "prim", type: "int", value: 7 }, c: { kind: "ref", id: "obj_2" } } },
    { func: "f", locals: { xs: { kind: "ref", id: "obj_1" }, total: { kind: "prim", type: "int", value: 1 } } },
  ],
  heap: {
    obj_1: { id: "obj_1", type: "list", length: 2, items: [{ kind: "prim", value: 4 }, { kind: "prim", value: 9 }] },
    obj_2: { id: "obj_2", type: "Counter", length: 1, fields: [["value", { kind: "prim", value: 12 }]] },
  },
};
const result = {
  exitCode: 1,
  outputs: [{ name: "stdout", text: "hi\n" }, { name: "stderr", text: "IndexError: out of range" }],
  visualization: { kind: "python", ok: false, steps: [step] },
};
const c = T.buildContext({ result, step, code: "x", fresh: true });
assert.equal(c.local("total"), 1, "innermost frame wins");
assert.deepEqual(c.items("xs"), [4, 9]);
assert.equal(c.len("xs"), 2);
assert.equal(c.field("c", "value"), 12);
assert.equal(c.depth, 2);
assert.equal(c.stdout, "hi\n");
assert.equal(c.stderr, "IndexError: out of range");
assert.equal(c.signal, "SIGSEGV");
assert.equal(c.lastError, "SIGSEGV");
assert.equal(c.ok, false);
assert.ok(c.fresh && c.ran);
assert.ok(!T.buildContext({ result, step, fresh: false }).fresh);
console.log(`tutorial: all checks passed (${ids.size} chapters across ${languages.length} tracks)`);
