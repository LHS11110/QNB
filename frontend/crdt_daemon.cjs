"use strict";

/* The server's CRDT worker (JSON lines on stdin/stdout, driven by qnb/collab.py's CrdtBridge).
 *
 * Every staged file lives here as a Yjs document for as long as it is staged, keyed by its docId,
 * so an edit costs only the size of the edit: the browser sends a Yjs update, it is applied here,
 * and the same update is what the server stores and broadcasts. The text and the full state are
 * produced only when asked (saving, opening, compaction). If this process restarts, the Python side
 * gets NO_DOC and loads the document again from its snapshot and stored updates. */

const readline = require("node:readline");
const { Y, applyText, createDoc, docIdOf, fromB64, hasMissingDeps, toB64, TEXT_KEY } = require("./collabcore.js");

const docs = new Map(); // docId -> { doc, ytext, disk, bytes }

function fail(code) {
  const err = new Error(code);
  err.code = code;
  throw err;
}

function entryOf(key) {
  const entry = docs.get(String(key));
  if (!entry) fail("NO_DOC");
  return entry;
}

const utf8Length = (text) => Buffer.byteLength(text, "utf8");

function register(key, doc, disk) {
  const ytext = doc.getText(TEXT_KEY);
  // bytes: an upper bound of the text's UTF-8 size, made exact again only when it nears the limit
  const entry = { doc, ytext, disk: String(disk ?? ""), bytes: utf8Length(ytext.toString()) };
  docs.set(String(key), entry);
  return entry;
}

/* Differs from the disk text? Equal lengths are the only case that needs the text itself. */
function isDirty(entry) {
  if (entry.ytext.length !== entry.disk.length) return true;
  return entry.ytext.toString() !== entry.disk;
}

function summary(entry, extra = {}) {
  return { dirty: isDirty(entry), length: entry.ytext.length, missing: hasMissingDeps(entry.doc), ...extra };
}

/* Upper bound of the UTF-16 units an update could add: the length of every struct it carries. */
function addedBound(update) {
  let total = 0;
  for (const struct of Y.decodeUpdate(update).structs) total += struct.length || 0;
  return total;
}

/* Refuse (TOO_LARGE) an update that would take the text past `limit` UTF-8 bytes, keeping
 * entry.bytes an upper bound afterwards. A UTF-16 unit is at most 3 bytes, so almost every update
 * passes on the bounds alone; only near the limit is the size measured, or the update tried on a copy. */
function checkLimit(entry, update, limit) {
  const added = addedBound(update) * 3;
  if (!limit || entry.bytes + added <= limit) { entry.bytes += added; return; }
  entry.bytes = utf8Length(entry.ytext.toString());
  if (entry.bytes + added <= limit) { entry.bytes += added; return; }
  const copy = new Y.Doc();
  Y.applyUpdate(copy, Y.encodeStateAsUpdate(entry.doc));
  Y.applyUpdate(copy, update);
  const after = utf8Length(copy.getText(TEXT_KEY).toString());
  if (after > limit) fail("TOO_LARGE");
  entry.bytes = after;
}

/* Run `change` on the document and return the Yjs update it produced (null when nothing changed). */
function capture(doc, change) {
  const updates = [];
  const onUpdate = (update) => updates.push(update);
  doc.on("update", onUpdate);
  try { change(); } finally { doc.off("update", onUpdate); }
  if (!updates.length) return null;
  return updates.length === 1 ? updates[0] : Y.mergeUpdates(updates);
}

function handleCommand(req) {
  switch (req.op) {
    case "create": {
      // A new document from the disk text; the caller stores the returned state as its snapshot.
      const entry = register(req.key, createDoc(req.key, req.text || ""), req.text || "");
      return summary(entry, { state: toB64(Y.encodeStateAsUpdate(entry.doc)) });
    }
    case "load": {
      // From a stored snapshot plus the updates received since it was taken.
      const doc = new Y.Doc();
      Y.applyUpdate(doc, fromB64(req.state));
      const updates = Array.isArray(req.updates) ? req.updates : [];
      if (updates.length) Y.applyUpdate(doc, Y.mergeUpdates(updates.map(fromB64)));
      if (docIdOf(doc) !== String(req.key)) fail("STALE_DOC");
      return summary(register(req.key, doc, req.disk));
    }
    case "resume": {
      // A document that was unstaged earlier, moved on to the current disk text, so copies still
      // open in tabs that lost their connection keep merging with it.
      const doc = new Y.Doc();
      Y.applyUpdate(doc, fromB64(req.state));
      if (docIdOf(doc) !== String(req.key)) fail("STALE_DOC");
      const entry = register(req.key, doc, req.text || "");
      applyText(entry.ytext, String(req.text || ""), entry.ytext.toString(), "server");
      return summary(entry, { state: toB64(Y.encodeStateAsUpdate(doc)) });
    }
    case "apply": {
      const entry = entryOf(req.key);
      if (req.docId != null && String(req.docId) !== String(req.key)) fail("STALE_DOC");
      const update = fromB64(req.update);
      checkLimit(entry, update, req.limit);
      Y.applyUpdate(entry.doc, update, "remote");
      return summary(entry);
    }
    case "update_text": {
      // Replace the whole text (MCP edits, plain writes); returns the update that did it.
      const entry = entryOf(req.key);
      const next = String(req.text ?? "");
      const size = utf8Length(next);
      if (req.limit && size > req.limit) fail("TOO_LARGE");
      const update = capture(entry.doc, () => applyText(entry.ytext, next, entry.ytext.toString(), "server"));
      entry.bytes = size;
      return summary(entry, { update: update ? toB64(update) : null });
    }
    case "text": {
      const entry = entryOf(req.key);
      return { text: entry.ytext.toString() };
    }
    case "state": {
      const entry = entryOf(req.key);
      return { state: toB64(Y.encodeStateAsUpdate(entry.doc)) };
    }
    case "saved": {
      // The current text is now on disk.
      const entry = entryOf(req.key);
      entry.disk = entry.ytext.toString();
      return summary(entry);
    }
    case "drop": {
      docs.delete(String(req.key));
      return {};
    }
    case "client_update": {
      // Stateless: what a client holding `state` would send after typing until the text is `text`
      // (tools and tests that do not run Yjs themselves).
      const doc = new Y.Doc();
      Y.applyUpdate(doc, fromB64(req.state));
      const ytext = doc.getText(TEXT_KEY);
      const update = capture(doc, () => applyText(ytext, String(req.text ?? ""), ytext.toString(), "client"));
      return { update: update ? toB64(update) : null, state: toB64(Y.encodeStateAsUpdate(doc)) };
    }
    default:
      throw new Error(`Unknown CRDT op: ${req.op}`);
  }
}

const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });

rl.on("line", (line) => {
  if (!line.trim()) return;
  let id = null;
  try {
    const req = JSON.parse(line);
    id = req.id ?? null;
    const result = handleCommand(req);
    process.stdout.write(JSON.stringify({ id, ok: true, result }) + "\n");
  } catch (err) {
    process.stdout.write(JSON.stringify({ id, ok: false, error: String(err?.code || err?.message || err) }) + "\n");
  }
});
