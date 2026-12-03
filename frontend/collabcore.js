/* Shared by the browser editor (editor.js) and the server's CRDT worker (crdt_daemon.cjs): the Yjs
 * document layout of a staged file, turning a new full text into minimal Y.Text edits, and base64.
 *
 * A staged file is one Y.Doc: Y.Text "text" holds the file, Y.Map "meta" holds "docId", the id the
 * server gave the document when it created it from disk. Copies of the same document share it; a
 * document created again from disk gets a new one, and copies with different ids are never merged
 * (merging unrelated histories that both contain the file's text would duplicate it). */
import * as Y from "yjs";
import DiffMatchPatch from "diff-match-patch";

export { Y };

export const TEXT_KEY = "text";
export const META_KEY = "meta";

const dmp = new DiffMatchPatch();
dmp.Diff_Timeout = 0.5; // seconds; past it the diff is coarser but still correct

const isHigh = (code) => code >= 0xd800 && code <= 0xdbff;
const isLow = (code) => code >= 0xdc00 && code <= 0xdfff;

export function createDoc(docId, text = "") {
  const doc = new Y.Doc();
  doc.transact(() => {
    doc.getMap(META_KEY).set("docId", String(docId));
    if (text) doc.getText(TEXT_KEY).insert(0, String(text));
  });
  return doc;
}

export function docIdOf(doc) {
  const id = doc.getMap(META_KEY).get("docId");
  return typeof id === "string" ? id : null;
}

/* True while the document holds updates whose dependencies it never received. */
export function hasMissingDeps(doc) {
  return Boolean(doc.store.pendingStructs || doc.store.pendingDs);
}

/* Edits turning `oldText` into `newText`: [{ index, remove, insert }] in ascending order, indexes in
 * `oldText` (UTF-16 units, as Y.Text counts). No edit boundary splits a surrogate pair: Yjs would
 * replace each half with U+FFFD. Separate hunks stay separate, so concurrent edits between them merge. */
export function textEdits(oldText, newText) {
  const a = String(oldText ?? "");
  const b = String(newText ?? "");
  if (a === b) return [];
  let start = 0;
  const max = Math.min(a.length, b.length);
  while (start < max && a.charCodeAt(start) === b.charCodeAt(start)) start++;
  let endA = a.length;
  let endB = b.length;
  while (endA > start && endB > start && a.charCodeAt(endA - 1) === b.charCodeAt(endB - 1)) { endA--; endB--; }
  const edits = [];
  const middleA = a.slice(start, endA);
  const middleB = b.slice(start, endB);
  if (!middleA || !middleB || middleA.length + middleB.length < 64) {
    edits.push({ index: start, remove: endA - start, insert: middleB });
  } else {
    const diffs = dmp.diff_main(middleA, middleB, false);
    dmp.diff_cleanupSemantic(diffs);
    let pos = start;
    let current = null;
    for (const [op, chunk] of diffs) {
      if (op === 0) {
        if (current) { edits.push(current); current = null; }
        pos += chunk.length;
      } else {
        current ||= { index: pos, remove: 0, insert: "" };
        if (op === -1) { current.remove += chunk.length; pos += chunk.length; }
        else current.insert += chunk;
      }
    }
    if (current) edits.push(current);
  }
  // Widen any edit that starts or ends inside a surrogate pair; the chars added are unchanged text.
  for (const edit of edits) {
    if (edit.index > 0 && edit.index < a.length && isHigh(a.charCodeAt(edit.index - 1)) && isLow(a.charCodeAt(edit.index))) {
      edit.index -= 1;
      edit.remove += 1;
      edit.insert = a[edit.index] + edit.insert;
    }
    const end = edit.index + edit.remove;
    if (end > 0 && end < a.length && isHigh(a.charCodeAt(end - 1)) && isLow(a.charCodeAt(end))) {
      edit.remove += 1;
      edit.insert += a[end];
    }
  }
  return edits.filter((edit) => edit.remove || edit.insert);
}

/* Change `ytext` (whose current content is `current`) to `next` in one transaction. */
export function applyText(ytext, next, current = ytext.toString(), origin = null) {
  const edits = textEdits(current, next);
  if (!edits.length) return false;
  ytext.doc.transact(() => {
    for (let i = edits.length - 1; i >= 0; i--) {
      const { index, remove, insert } = edits[i];
      if (remove) ytext.delete(index, remove);
      if (insert) ytext.insert(index, insert);
    }
  }, origin);
  return true;
}

/* Character-level 3-way merge of two edits of `base`, done by Yjs on throwaway documents. */
export function mergeText(base, theirs, mine) {
  const root = new Y.Doc();
  root.getText(TEXT_KEY).insert(0, String(base));
  const state = Y.encodeStateAsUpdate(root);
  const a = new Y.Doc();
  const b = new Y.Doc();
  Y.applyUpdate(a, state);
  Y.applyUpdate(b, state);
  applyText(a.getText(TEXT_KEY), String(theirs), String(base));
  applyText(b.getText(TEXT_KEY), String(mine), String(base));
  Y.applyUpdate(a, Y.encodeStateAsUpdate(b, Y.encodeStateVector(a)));
  return a.getText(TEXT_KEY).toString();
}

export function toB64(bytes) {
  if (typeof Buffer !== "undefined") return Buffer.from(bytes.buffer, bytes.byteOffset, bytes.byteLength).toString("base64");
  let binary = "";
  for (let i = 0; i < bytes.length; i += 0x8000) binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(binary);
}

export function fromB64(text) {
  if (typeof Buffer !== "undefined") return new Uint8Array(Buffer.from(String(text), "base64"));
  const binary = atob(String(text));
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  return bytes;
}
