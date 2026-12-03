const assert = require("node:assert/strict");
const presence = require("../../qnb/static/presence.js");

function testColorIsStableAndFromPalette() {
  assert.equal(presence.colorFor(7), presence.colorFor(7));
  assert.equal(presence.colorFor("7"), presence.colorFor(7));
  const seen = new Set();
  for (let id = 1; id <= 64; id++) {
    const color = presence.colorFor(id);
    assert.ok(presence.PALETTE.includes(color));
    seen.add(color);
  }
  assert.ok(seen.size >= presence.PALETTE.length - 1, "ids spread over the palette");
}

function testPointerPayloadWindowFractionAndAnchor() {
  assert.deepEqual(presence.pointerPayload(200, 50, 800, 400, null), { type: "pointer", vx: 0.25, vy: 0.125 });
  assert.deepEqual(presence.pointerPayload(-5, 900, 800, 400, null), { type: "pointer", vx: 0, vy: 1 });
  assert.equal(presence.pointerPayload(1, 1, 0, 400, null), null);
  assert.equal(presence.pointerPayload(NaN, 1, 800, 400, null), null);
  assert.deepEqual(
    presence.pointerPayload(100, 100, 1000, 1000, { path: "/a.py", line: 3, col: 7, ox: 2.26, oy: -1.04 }),
    { type: "pointer", vx: 0.1, vy: 0.1, path: "/a.py", line: 3, col: 7, ox: 2.3, oy: -1 },
  );
  // an incomplete anchor sends only the window position
  assert.deepEqual(presence.pointerPayload(100, 100, 1000, 1000, { path: "/a.py", line: 3 }),
    { type: "pointer", vx: 0.1, vy: 0.1 });
}

function testResolvePointPrefersVisibleCode() {
  const msg = { vx: 0.5, vy: 0.25, path: "/a.py", line: 2, col: 1, ox: 3, oy: 4 };
  assert.deepEqual(presence.resolvePoint(msg, 1000, 800, () => ({ x: 11, y: 22 })), { x: 11, y: 22 });
  // the file is not shown here (or that line is scrolled away): fall back to the window fraction
  assert.deepEqual(presence.resolvePoint(msg, 1000, 800, () => null), { x: 500, y: 200 });
  assert.deepEqual(presence.resolvePoint({ vx: 1, vy: 0 }, 1000, 800, null), { x: 1000, y: 0 });
}

function testSettingDefaultsToVisible() {
  const store = (value) => ({ getItem: () => value });
  assert.equal(presence.readSetting(store(null)), true);
  assert.equal(presence.readSetting(store("1")), true);
  assert.equal(presence.readSetting(store("0")), false);
  assert.equal(presence.readSetting({ getItem() { throw new Error("blocked"); } }), true);
}

testColorIsStableAndFromPalette();
testPointerPayloadWindowFractionAndAnchor();
testResolvePointPrefersVisibleCode();
testSettingDefaultsToVisible();
console.log("presence tests passed");
