const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

// Load the worklet file with a minimal AudioWorkletGlobalScope.
const processors = {};
class Port { postMessage(message) { this.sent = (this.sent || []).concat([message]); } }
class AudioWorkletProcessor { constructor() { this.port = new Port(); } }
const scope = { sampleRate: 48000, AudioWorkletProcessor, registerProcessor: (name, cls) => { processors[name] = cls; }, Float32Array, Uint8Array, Math, Map, Object, Number };
vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../../qnb/static/voice-worklet.js"), "utf8"), scope);

function testPerSpeakerGain() {
  const p = new processors["qnb-playback"]();
  const frame = new Uint8Array(640 * 3).fill(0xcf); // a quiet constant mu-law value (no clipping when mixed)
  p.port.onmessage({ data: { slot: 1, data: frame } });
  p.port.onmessage({ data: { slot: 2, data: frame } });
  const run = () => { const out = [new Float32Array(128)]; p.process([], [out]); return out[0][64]; };
  const both = run();
  p.port.onmessage({ data: { gains: { 2: 0 } } });
  const oneMuted = run();
  assert.ok(Math.abs(oneMuted * 2 - both) < 1e-6, `muting one of two equal speakers halves the mix (${both} vs ${oneMuted})`);
  p.port.onmessage({ data: { gains: { 1: 2, 2: 0 } } });
  assert.ok(Math.abs(run() - both) < 1e-6, "200% on one speaker equals both at 100%");
}

function testStreamPlaysStereoAfterJitterBuffer() {
  const s = new processors["qnb-stream"]();
  const frames = 960;
  const planar = new Float32Array(frames * 2);
  planar.fill(0.25, 0, frames);
  planar.fill(-0.5, frames);
  const out = () => { const o = [new Float32Array(128), new Float32Array(128)]; s.process([], [o]); return o; };
  s.port.onmessage({ data: { planar, frames, channels: 2, rate: 48000 } });
  assert.equal(out()[0][10], 0, "silent until 100 ms are buffered");
  for (let i = 0; i < 5; i++) s.port.onmessage({ data: { planar, frames, channels: 2, rate: 48000 } });
  const [l, r] = out();
  assert.ok(Math.abs(l[10] - 0.25) < 1e-6 && Math.abs(r[10] + 0.5) < 1e-6, "left and right stay separate");
}

function testTapEmitsPlanarStereoBlocks() {
  const t = new processors["qnb-tap"]();
  const l = new Float32Array(128).fill(0.1);
  const r = new Float32Array(128).fill(0.2);
  for (let i = 0; i < 8; i++) t.process([[l, r]], [[new Float32Array(128), new Float32Array(128)]]);
  const [block] = t.port.sent;
  assert.equal(block.frames, 960);
  assert.ok(Math.abs(block.planar[0] - 0.1) < 1e-6 && Math.abs(block.planar[960] - 0.2) < 1e-6);
}

testPerSpeakerGain();
testStreamPlaysStereoAfterJitterBuffer();
testTapEmitsPlanarStereoBlocks();
console.log("voice worklet tests passed");
