const assert = require("node:assert/strict");
const { _internal } = require("../../qnb/static/agentlink.js");
const { diffContexts, makeChannel } = _internal;

const base = {
  path: "/a.py", openFiles: ["/a.py"], focused: true, hidden: false, view: "editor",
  cursor: { line: 1, column: 1 }, selections: [], visible: { fromLine: 1, toLine: 30 },
};
const kinds = (events) => events.map((e) => e.kind);

function testFirstContextAnnouncesOpenFilesAndFocus() {
  assert.deepEqual(kinds(diffContexts(null, base)), ["file_open", "file_focus", "scroll"]);
}

function testOpenCloseAndSwitch() {
  const next = { ...base, path: "/b.py", openFiles: ["/b.py"], visible: { fromLine: 1, toLine: 20 } };
  const events = diffContexts(base, next);
  assert.deepEqual(kinds(events), ["file_open", "file_close", "file_focus", "scroll"]);
  assert.equal(events[2].previous, "/a.py");
}

function testCursorSelectionAndScroll() {
  assert.deepEqual(kinds(diffContexts(base, { ...base, cursor: { line: 5, column: 2 } })), ["cursor"]);
  const dragged = { ...base, cursor: { line: 3, column: 4 },
    selections: [{ from: { line: 1, column: 1 }, to: { line: 3, column: 4 }, text: "abc" }] };
  const sel = diffContexts(base, dragged);
  assert.deepEqual(kinds(sel), ["selection"]);
  assert.equal(sel[0].selections[0].text, "abc");
  // clearing the selection is reported too
  assert.deepEqual(kinds(diffContexts(dragged, base)), ["selection"]);
  assert.deepEqual(kinds(diffContexts(base, { ...base, visible: { fromLine: 40, toLine: 70 } })), ["scroll"]);
  assert.deepEqual(diffContexts(base, { ...base }), []);
}

function testWindowFocusVisibilityAndView() {
  assert.deepEqual(kinds(diffContexts(base, { ...base, focused: false })), ["window_blur"]);
  assert.deepEqual(kinds(diffContexts(base, { ...base, hidden: true })), ["visibility"]);
  assert.deepEqual(kinds(diffContexts(base, { ...base, view: "graph" })), ["view"]);
}

async function testChannelRoundTripAndReplay() {
  const c2s = crypto.getRandomValues(new Uint8Array(32));
  const s2c = crypto.getRandomValues(new Uint8Array(32));
  const client = await makeChannel("al-test", c2s, s2c, { client: true });
  const server = await makeChannel("al-test", c2s, s2c, { client: false });
  const frames = await Promise.all([client.seal({ n: 1 }), client.seal({ n: 2 }, new Uint8Array([5]))]);
  assert.deepEqual((await server.open(frames[0])).message, { n: 1 });
  const second = await server.open(frames[1]);
  assert.deepEqual(second.message, { n: 2 });
  assert.deepEqual([...second.attachment], [5]);
  await assert.rejects(server.open(frames[1]), /out-of-order|replayed/);
  const tampered = new Uint8Array(await client.seal({ n: 3 }));
  tampered[tampered.length - 1] ^= 1;
  await assert.rejects(server.open(tampered));
}

(async () => {
  testFirstContextAnnouncesOpenFilesAndFocus();
  testOpenCloseAndSwitch();
  testCursorSelectionAndScroll();
  testWindowFocusVisibilityAndView();
  await testChannelRoundTripAndReplay();
  console.log("agentlink tests passed");
})().catch((err) => { console.error(err); process.exit(1); });
