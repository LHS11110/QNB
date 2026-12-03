// node tests/js/collabsession.test.cjs — the editor's CRDT copy: remote patches, the guard against
// merging a document the server re-created from disk, and reconciling after a re-attach.
const assert = require("node:assert/strict");
const path = require("node:path");
const { pathToFileURL } = require("node:url");

(async () => {
  const root = path.join(__dirname, "..", "..", "frontend");
  const { CollabSession, mergeText } = await import(pathToFileURL(path.join(root, "editor.js")).href);
  const A = require(path.join(root, "node_modules", "@automerge", "automerge"));
  const b64 = (bytes) => Buffer.from(bytes).toString("base64");

  // same document: remote edits merge with local ones
  const server = A.from({ fileId: "f", text: "hello\n" });
  const alice = CollabSession.fromBase64(b64(A.save(server)));
  const bob = CollabSession.fromBase64(b64(A.save(server)));
  const a = alice.applyLocalText("hello alice\n");
  bob.applyLocalText("bob hello\n");
  assert.equal(bob.applyRemotePatch({ changesBase64: a.changesBase64, docBase64: a.docBase64 }), "bob hello alice\n");

  // the server re-created the document from disk: never merged, the caller must re-attach
  const recreated = A.from({ fileId: "f", text: "hello alice\n" });
  assert.equal(alice.applyRemotePatch({ changesBase64: [], docBase64: b64(A.save(recreated)) }), null);
  assert.equal(alice.text, "hello alice\n", "a refused patch leaves the copy untouched");

  // reconcile with an unrelated document: this tab's unacknowledged edits are re-applied with a
  // 3-way merge against the last synced text, keeping what others typed in the meantime
  const base = "def f0():\ndef f1():\n";
  const lost = A.from({ fileId: "f", text: base });
  const erin = CollabSession.fromBase64(b64(A.save(lost)));
  erin.applyLocalText("def f0():  # erin\ndef f1():\n");
  const fresh = A.change(A.from({ fileId: "f", text: base }), (d) => A.updateText(d, ["text"], "def f0():\ndef f1():  # bob\n"));
  let out = erin.reconcile(b64(A.save(fresh)), { base });
  assert.deepEqual([out.related, out.text, out.push], [false, "def f0():  # erin\ndef f1():  # bob\n", true]);
  // ...and the server copy is taken as is when nothing is left to re-apply
  const carol = CollabSession.fromBase64(b64(A.save(server)));
  out = carol.reconcile(b64(A.save(recreated)), { base: null });
  assert.deepEqual([out.related, out.text, out.push], [false, "hello alice\n", false]);

  // reconcile with the same document: merges, and asks to push only what the server lacks
  const dave = CollabSession.fromBase64(b64(A.save(server)));
  dave.applyLocalText("hello dave\n");
  out = dave.reconcile(b64(A.save(server)));
  assert.deepEqual([out.related, out.text, out.push], [true, "hello dave\n", true]);
  out = dave.reconcile(dave.toBase64());
  assert.equal(out.push, false);
  assert.equal(mergeText("a\nb\n", "A\nb\n", "a\nB\n"), "A\nB\n");
  console.log("collabsession tests ok");
})().catch((err) => { console.error(err); process.exit(1); });
