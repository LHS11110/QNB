// node tests/js/collabsession.test.cjs — the editor's CRDT copy (Yjs): local edits queue as small
// updates until acknowledged, remote updates merge, a copy of another document is never merged, and
// reconciling after a re-attach; plus the text diff that turns a new text into Y.Text edits.
const assert = require("node:assert/strict");
const path = require("node:path");
const { pathToFileURL } = require("node:url");

(async () => {
  const root = path.join(__dirname, "..", "..", "frontend");
  const { CollabSession, mergeText } = await import(pathToFileURL(path.join(root, "editor.js")).href);
  const core = await import(pathToFileURL(path.join(root, "collabcore.js")).href);
  const { Y, createDoc, textEdits, applyText, toB64 } = core;
  const state = (doc) => toB64(Y.encodeStateAsUpdate(doc));

  // same document: local edits queue as updates; remote updates merge with local ones
  const server = createDoc("doc-1", "hello\n");
  const alice = CollabSession.fromBase64(state(server));
  const bob = CollabSession.fromBase64(state(server));
  assert.equal(alice.docId, "doc-1");
  alice.applyLocalText("hello alice\n");
  bob.applyLocalText("bob hello\n");
  const sent = alice.takePending();
  assert.ok(sent && sent.update.length < 200, "an edit travels as a small update, not the document");
  assert.deepEqual(bob.applyRemoteUpdate(sent.update, "doc-1"), { text: "bob hello alice\n", missing: false });
  alice.ack(sent.upTo);
  assert.equal(alice.hasPending(), false);

  // edits made while a send is in flight stay queued after its acknowledgement
  const carol = CollabSession.fromBase64(state(server));
  carol.applyLocalText("hello c1\n");
  const inFlight = carol.takePending();
  carol.applyLocalText("hello c1 c2\n");
  carol.ack(inFlight.upTo);
  assert.equal(carol.hasPending(), true);
  const rest = carol.takePending();
  const check = CollabSession.fromBase64(state(server));
  check.applyRemoteUpdate(inFlight.update);
  assert.equal(check.applyRemoteUpdate(rest.update).text, "hello c1 c2\n");

  // an update whose history this copy lacks, or from another document: the caller must re-attach
  const dave = CollabSession.fromBase64(state(server));
  const d1 = CollabSession.fromBase64(state(server));
  d1.applyLocalText("hello 1\n");
  d1.takePending();
  d1.pending = [];
  d1.applyLocalText("hello 1 2\n");
  assert.equal(dave.applyRemoteUpdate(d1.takePending().update).missing, true);
  assert.equal(CollabSession.fromBase64(state(server)).applyRemoteUpdate(sent.update, "other-doc").missing, true);

  // reconcile with another document (the server created it again from disk): this tab's own
  // unacknowledged edits are re-applied with a 3-way merge against the last synced text
  const base = "def f0():\ndef f1():\n";
  const erin = CollabSession.fromBase64(state(createDoc("old", base)));
  erin.applyLocalText("def f0():  # erin\ndef f1():\n");
  const fresh = createDoc("new", base);
  applyText(fresh.getText("text"), "def f0():\ndef f1():  # bob\n");
  let out = erin.reconcile(state(fresh), { base });
  assert.deepEqual([out.related, out.text, out.push], [false, "def f0():  # erin\ndef f1():  # bob\n", true]);
  assert.equal(erin.docId, "new");
  const pushed = erin.takePending();
  const serverCopy = CollabSession.fromBase64(state(fresh));
  assert.equal(serverCopy.applyRemoteUpdate(pushed.update).text, "def f0():  # erin\ndef f1():  # bob\n");
  // ...and the server copy is taken as is when nothing is left to re-apply
  const frank = CollabSession.fromBase64(state(server));
  out = frank.reconcile(state(createDoc("again", "hello alice\n")), { base: null });
  assert.deepEqual([out.related, out.text, out.push], [false, "hello alice\n", false]);

  // reconcile with the same document: merges, and queues only what the server lacks
  const gina = CollabSession.fromBase64(state(server));
  gina.applyLocalText("hello gina\n");
  out = gina.reconcile(state(server));
  assert.deepEqual([out.related, out.text, out.push], [true, "hello gina\n", true]);
  out = gina.reconcile(gina.toBase64());
  assert.equal(out.push, false);
  assert.equal(gina.hasPending(), false);

  // text diff: separate hunks stay separate edits, surrogate pairs are never split
  assert.deepEqual(textEdits("abc", "abc"), []);
  const far = "x".repeat(100);
  assert.deepEqual(textEdits(`A${far}B${far}C`, `A1${far}B${far}C2`).map((e) => [e.index, e.remove, e.insert]),
    [[1, 0, "1"], [203, 0, "2"]]);
  for (const [a, b] of [["😀", "😃"], ["a😀b", "a😃b"], ["😀😀", "😀"], ["x😀", "x😀😁"], ["😁😀", "😀"]]) {
    const doc = createDoc("s", a);
    applyText(doc.getText("text"), b);
    assert.equal(doc.getText("text").toString(), b, `${a} -> ${b}`);
  }
  assert.equal(mergeText("a\nb\n", "A\nb\n", "a\nB\n"), "A\nB\n");
  console.log("collabsession tests ok");
})().catch((err) => { console.error(err); process.exit(1); });
