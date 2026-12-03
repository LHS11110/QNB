const assert = require("node:assert/strict");
const {
  DEFAULT_PRESETS,
  checkPortCompatibility,
  layoutWiringDiagram,
  hitTestDiagram,
  mutateWorkflow,
} = require("../../qnb/static/agentview.js");

function testLayoutsAndHitTesting() {
  for (const preset of DEFAULT_PRESETS) {
    const layout = layoutWiringDiagram(preset.spec);
    assert.ok(layout.width > 0 && layout.height > 0, `Preset ${preset.id} must have positive dimensions`);
    assert.ok(layout.boxes.length >= 2, `Preset ${preset.id} must lay out boxes`);
    assert.ok(layout.frames.length >= 1, `Preset ${preset.id} must lay out operadic frames`);
    assert.ok(layout.wires.length >= 2, `Preset ${preset.id} must lay out wires`);

    for (const box of layout.boxes) {
      assert.ok(Number.isFinite(box.x) && Number.isFinite(box.y));
      assert.ok(box.w > 0 && box.h > 0);
      const hit = hitTestDiagram(layout, box.x + box.w / 2, box.y + box.h / 2);
      assert.equal(hit?.type, "box");
      assert.equal(hit?.id, box.id);
    }
    for (const port of layout.ports) {
      const hit = hitTestDiagram(layout, port.x, port.y);
      assert.equal(hit?.type, "port");
      assert.equal(hit?.id, port.id);
    }
    assert.equal(hitTestDiagram(layout, -999, -999), null);
  }

  const traced = layoutWiringDiagram(DEFAULT_PRESETS[0].spec);
  assert.ok(traced.wires.some((w) => w.kind === "trace" && typeof w.loopTop === "number"), "Traced preset must emit loopTop feedback wire");

  const pullback = layoutWiringDiagram(DEFAULT_PRESETS[1].spec);
  assert.ok(pullback.wires.some((w) => w.kind === "pullback"), "Pullback preset must emit fiber comparison wires");
}

function testMutationsAndPortChecks() {
  let spec = JSON.parse(JSON.stringify(DEFAULT_PRESETS[0].spec));
  const beforeCount = layoutWiringDiagram(spec).boxes.length;

  spec = mutateWorkflow(spec, { type: "addAgent", targetId: "cat_architect", label: "추가 검토자" });
  assert.equal(layoutWiringDiagram(spec).boxes.length, beforeCount + 1);

  spec = mutateWorkflow(spec, { type: "addVerifier", targetId: "cat_formal_gate", label: "추가 게이트" });
  assert.equal(layoutWiringDiagram(spec).boxes.length, beforeCount + 2);

  spec = mutateWorkflow(spec, { type: "wrapParallel", targetId: "cat_architect" });
  const parLayout = layoutWiringDiagram(spec);
  assert.ok(parLayout.frames.some((f) => f.kind === "parallel"));

  spec = mutateWorkflow(spec, { type: "wrapLens", targetId: "trace_loop" });
  const lensLayout = layoutWiringDiagram(spec);
  assert.ok(lensLayout.frames.some((f) => f.kind === "lens"));

  spec = mutateWorkflow(spec, { type: "updateNode", targetId: "cat_architect", patch: { label: "수정된 설계자" } });
  assert.ok(layoutWiringDiagram(spec).boxes.some((b) => b.label === "수정된 설계자"));

  // Port compatibility checks
  const okErrs = checkPortCompatibility(
    { cat_source: { type: "string", required: true }, count: { type: "integer", required: true } },
    { cat_source: { type: "string", required: true }, count: { type: "number", required: true } },
  );
  assert.deepEqual(okErrs, []);

  const badErrs = checkPortCompatibility(
    { cat_source: { type: "string", required: true } },
    { cat_source: { type: "integer", required: true }, missing_field: { type: "boolean", required: true } },
  );
  assert.equal(badErrs.length, 2);
}

testLayoutsAndHitTesting();
testMutationsAndPortChecks();
console.log("agentview.test.cjs: all assertions passed");
