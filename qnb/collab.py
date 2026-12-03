"""Backend staging area for files open in the IDE: real-time co-editing on Yjs, broadcasting and auto-save.

A file is staged while at least one session (browser tab or MCP agent) has it open. Its Yjs document
lives in the CRDT worker (crdt_daemon.cjs) for that time. An edit travels as a Yjs update: the
client's update is applied there, appended to ``staged_doc_updates`` and broadcast to the others as
is, so the cost of an edit follows the size of the edit, not of the file. ``staged_docs`` keeps a
snapshot (the document state) plus the disk text; updates are folded into a new snapshot every
COMPACT_UPDATES updates / COMPACT_BYTES bytes and when the file is saved. When the last session
leaves, unsaved changes are written to disk and the file is unstaged."""

import json
import os
import queue
import shutil
import subprocess
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock, RLock

from . import runtime, store
from .runtime import RequestError

COLLAB_TEXT_LIMIT = 4 * 1024 * 1024  # UTF-8 bytes of a file that can be co-edited
READ_ONLY_LIMIT = runtime.LARGE_FILE_LIMIT  # larger files are not opened at all; up to this, read-only
RETIRED_DOCS = 64  # unstaged documents kept per workspace so a later staging continues their history
RETIRED_BYTES = 24 * 1024 * 1024
COMPACT_UPDATES = 200  # stored updates per document before they are folded into its snapshot
COMPACT_BYTES = 256 * 1024
STALE_DOC_STATUS = 410  # tells the client to re-open (re-attach) the file and reconcile its copy
CRDT_SCRIPT = Path(__file__).with_name("crdt_daemon.cjs")


def _find_node():
    candidates = [
        os.environ.get("QNB_NODE_BIN"),
        "/usr/local/bin/node",
        "/usr/bin/node",
        shutil.which("node"),
    ]
    for cand in candidates:
        if cand and Path(cand).exists():
            return cand
    raise RequestError("CRDT 런타임(node)을 찾을 수 없습니다.", 503)


class MissingDoc(RequestError):
    """The worker does not hold the document (it restarted): load it again from the database."""

    def __init__(self):
        super().__init__("실시간 협업 문서를 다시 불러와야 합니다.", 503)


def too_large_error():
    return RequestError(
        f"실시간 공동 편집은 {COLLAB_TEXT_LIMIT // (1024 * 1024)} MiB 이하 텍스트 파일만 지원합니다. "
        "이 편집은 반영되지 않았습니다.", 413)


class CrdtBridge:
    """Thread-safe persistent Node.js worker speaking JSON lines (see crdt_daemon.cjs)."""

    def __init__(self, script=CRDT_SCRIPT):
        self.script = Path(script)
        self.lock = Lock()
        self.proc = None

    def _ensure_proc(self):
        if self.proc is not None and self.proc.poll() is None:
            return self.proc
        if not self.script.exists():
            raise RequestError("CRDT 번들(crdt_daemon.cjs)을 찾을 수 없습니다.", 503)
        node_bin = _find_node()
        self.proc = subprocess.Popen(
            [node_bin, "--max-old-space-size=1024", str(self.script)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        return self.proc

    def restart(self):
        """Stop the worker; the next call starts a fresh one holding no documents."""
        with self.lock:
            if self.proc is not None:
                try:
                    self.proc.kill()
                    self.proc.wait(timeout=2)
                except (OSError, subprocess.SubprocessError):
                    pass
            self.proc = None

    def call(self, op, **kwargs):
        req_id = uuid.uuid4().hex
        payload = json.dumps({"id": req_id, "op": op, **kwargs}, ensure_ascii=False) + "\n"
        with self.lock:
            for attempt in range(2):
                proc = self._ensure_proc()
                try:
                    proc.stdin.write(payload)
                    proc.stdin.flush()
                    line = proc.stdout.readline()
                    if not line:
                        raise BrokenPipeError("CRDT worker EOF")
                    resp = json.loads(line)
                except (BrokenPipeError, OSError, ValueError) as err:
                    try:
                        proc.kill()
                        proc.wait(timeout=1)
                    except (OSError, subprocess.SubprocessError):
                        pass
                    self.proc = None
                    if attempt == 1:
                        raise RequestError("실시간 협업 엔진이 응답하지 않습니다.", 503) from err
                    if op != "create" and kwargs.get("key"):
                        raise MissingDoc() from err  # the new worker holds no documents yet
                    continue
                if resp.get("ok"):
                    return resp["result"]
                error = resp.get("error")
                if error == "NO_DOC":
                    raise MissingDoc()
                if error == "STALE_DOC":
                    # the client holds a copy of another document (the file was staged again): re-open
                    raise RequestError("파일이 서버에서 다시 열려 편집 문서를 다시 맞춥니다.", STALE_DOC_STATUS)
                if error == "TOO_LARGE":
                    raise too_large_error()
                raise RequestError(f"실시간 협업 병합 오류: {error or 'unknown'}", 409)

    # documents held by the worker
    def create(self, key, text):
        return self.call("create", key=key, text=text)

    def load(self, key, state, updates, disk):
        return self.call("load", key=key, state=state, updates=updates, disk=disk)

    def resume(self, key, state, text):
        return self.call("resume", key=key, state=state, text=text)

    def apply(self, key, update, doc_id=None):
        return self.call("apply", key=key, update=update, docId=doc_id, limit=COLLAB_TEXT_LIMIT)

    def update_text(self, key, text):
        return self.call("update_text", key=key, text=text, limit=COLLAB_TEXT_LIMIT)

    def text(self, key):
        return self.call("text", key=key)["text"]

    def state(self, key):
        return self.call("state", key=key)["state"]

    def saved(self, key):
        return self.call("saved", key=key)

    def drop(self, key):
        return self.call("drop", key=key)

    # stateless, for tools and tests that do not run Yjs: the update a client holding `state` sends
    # after changing the text to `text`
    def client_update(self, state, text):
        return self.call("client_update", state=state, text=text)


@dataclass
class StagedFile:
    owner_id: int
    vm_id: int
    path: str
    doc_id: str  # the Yjs document's id, also its key in the worker and in staged_doc_updates
    file_id: str
    disk_etag: str
    disk_resource_id: str
    dirty: bool = False
    chunked: bool = False
    length: int = 0  # UTF-16 units, as Yjs counts
    next_seq: int = 1
    stored_updates: int = 0  # since the last snapshot
    stored_bytes: int = 0
    active_sessions: dict = field(default_factory=dict)  # session_id -> actor dict
    cursors: dict = field(default_factory=dict)  # session_id -> {"line": int, "col": int | None}

    def collaborators(self):
        seen = {}
        for sid, actor in self.active_sessions.items():
            cursor = self.cursors.get(sid) or {}
            seen[sid] = {
                "sessionId": sid,
                "accountId": actor.get("accountId"),
                "email": actor.get("email", ""),
                "nickname": actor.get("nickname", ""),
                "handle": actor.get("handle", actor.get("nickname", "")),
                "kind": actor.get("kind", "browser"),
                "cursorLine": cursor.get("line"),
                "cursorCol": cursor.get("col"),
            }
        return list(seen.values())


@dataclass
class WorkspaceRoom:
    owner_id: int
    lock: RLock = field(default_factory=RLock)
    files: dict = field(default_factory=dict)  # path -> StagedFile
    clients: dict = field(default_factory=dict)  # session_id -> {"queue": Queue, "actor": dict}
    # path -> (doc_id, state_b64) of documents unstaged when their last user left, newest last.
    # Staging the file again continues that document, so copies still open in a tab that lost its
    # connection keep merging with the new staging instead of being refused as unrelated.
    retired: dict = field(default_factory=dict)

    def retire(self, doc_id, path, state):
        self.retired.pop(path, None)
        self.retired[path] = (doc_id, state)
        size = sum(len(doc) for _, doc in self.retired.values())
        while self.retired and (len(self.retired) > RETIRED_DOCS or size > RETIRED_BYTES):
            oldest = next(iter(self.retired))
            size -= len(self.retired.pop(oldest)[1])

    def forget(self, path, *, children=False):
        prefix = path.rstrip("/") + "/"
        for key in [k for k in self.retired if k == path or (children and k.startswith(prefix))]:
            del self.retired[key]


def _actor_payload(account, *, kind="browser"):
    email = account["email"] if "email" in account.keys() else ""
    nick = ""
    if "nickname" in account.keys() and account["nickname"]:
        nick = account["nickname"]
    if not nick and email:
        nick = email.split("@", 1)[0]
    tag = account["tag"] if "tag" in account.keys() and account["tag"] else ""
    nick = nick or f"user-{account['id']}"
    return {
        "accountId": account["id"],
        "email": email,
        "nickname": nick,
        "tag": tag,
        "handle": f"{nick}#{tag}" if tag else nick,
        "kind": kind,
    }


MAX_CURSOR_LINE = 10_000_000
MAX_CURSOR_COL = 1_000_000
POINTER_QUEUE_LIMIT = 128  # of a client's 256 queue slots; the rest stay free for document events
POINTER_OFFSET_LIMIT = 4000.0


def valid_cursor(line, col):
    if type(line) is not int or not 1 <= line <= MAX_CURSOR_LINE:
        return False
    return col is None or (type(col) is int and 0 <= col <= MAX_CURSOR_COL)


def _fraction(value):
    if type(value) not in (int, float) or value != value:
        return None
    return round(min(1.0, max(0.0, float(value))), 4)


def _offset(value):
    if type(value) not in (int, float) or value != value:
        return 0.0
    return round(min(POINTER_OFFSET_LIMIT, max(-POINTER_OFFSET_LIMIT, float(value))), 1)


def pointer_event(session_id, actor, data):
    """Validated pointer broadcast: a window fraction, plus a text anchor when over a file editor."""
    base = {
        "type": "pointer",
        "sessionId": session_id,
        "accountId": actor.get("accountId"),
        "nickname": actor.get("nickname", ""),
        "handle": actor.get("handle", ""),
    }
    if data.get("hidden") is True:
        return base | {"hidden": True}
    vx, vy = _fraction(data.get("vx")), _fraction(data.get("vy"))
    if vx is None or vy is None:
        return None
    event = base | {"vx": vx, "vy": vy}
    path = data.get("path")
    if path is not None:
        try:
            path = runtime.path(path)
        except RequestError:
            return event
        if valid_cursor(data.get("line"), data.get("col")) and data.get("col") is not None:
            event |= {"path": path, "line": data["line"], "col": data["col"],
                      "ox": _offset(data.get("ox")), "oy": _offset(data.get("oy"))}
    return event


def actor_from_account(account, *, kind="browser"):
    return _actor_payload(account, kind=kind)




class StagingManager:
    """Server-side staging area coordinating clients, the Yjs documents and the VM filesystem."""

    def __init__(self, bridge=None):
        self.bridge = bridge or CrdtBridge()
        self._rooms_lock = Lock()
        self._rooms = {}

    def _room(self, owner_id):
        with self._rooms_lock:
            room = self._rooms.get(owner_id)
            if room is None:
                room = WorkspaceRoom(owner_id=owner_id)
                self._rooms[owner_id] = room
            return room

    def reset_for_tests(self):
        """Forget every room and document, as a server restart does."""
        with self._rooms_lock:
            self._rooms.clear()
        self.bridge.restart()

    # ------------------------------------------------------------------ persistence

    def _write_row(self, entry, *, disk_text, snapshot):
        """Store the document's snapshot and disk text; the stored updates are folded into it."""
        with store.database() as db:
            db.execute("""
                INSERT INTO staged_docs (owner_id, path, vm_id, doc_id, file_id, disk_etag, disk_resource_id,
                                         disk_text, snapshot, chunked, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, unixepoch())
                ON CONFLICT(owner_id, path) DO UPDATE SET
                    vm_id = excluded.vm_id, doc_id = excluded.doc_id, file_id = excluded.file_id,
                    disk_etag = excluded.disk_etag, disk_resource_id = excluded.disk_resource_id,
                    disk_text = excluded.disk_text, snapshot = excluded.snapshot,
                    chunked = excluded.chunked, updated_at = unixepoch()
            """, (entry.owner_id, entry.path, entry.vm_id, entry.doc_id, entry.file_id, entry.disk_etag,
                  entry.disk_resource_id, disk_text, snapshot, 1 if entry.chunked else 0))
            db.execute("DELETE FROM staged_doc_updates WHERE doc_id = ?", (entry.doc_id,))
        entry.stored_updates = entry.stored_bytes = 0

    def _compact(self, entry):
        """Fold the stored updates into a new snapshot (the disk text is unchanged)."""
        state = self._doc_call(entry, self.bridge.state)
        with store.database() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE staged_docs SET snapshot = ?, updated_at = unixepoch() WHERE owner_id = ? AND path = ?",
                       (state, entry.owner_id, entry.path))
            db.execute("DELETE FROM staged_doc_updates WHERE doc_id = ?", (entry.doc_id,))
        entry.stored_updates = entry.stored_bytes = 0

    def _append_update(self, entry, update):
        """Store one update (only its own bytes); compact once enough have piled up."""
        with store.database() as db:
            db.execute("INSERT INTO staged_doc_updates (doc_id, seq, data) VALUES (?, ?, ?)",
                       (entry.doc_id, entry.next_seq, update))
        entry.next_seq += 1
        entry.stored_updates += 1
        entry.stored_bytes += len(update)
        if entry.stored_updates >= COMPACT_UPDATES or entry.stored_bytes >= COMPACT_BYTES:
            self._compact(entry)

    @staticmethod
    def _delete_rows(owner_id, path, *, children=False):
        with store.database() as db:
            if children:
                rows = db.execute("SELECT doc_id FROM staged_docs WHERE owner_id = ? AND (path = ? OR path LIKE ?)",
                                  (owner_id, path, path.rstrip("/") + "/%")).fetchall()
            else:
                rows = db.execute("SELECT doc_id FROM staged_docs WHERE owner_id = ? AND path = ?",
                                  (owner_id, path)).fetchall()
            for row in rows:
                db.execute("DELETE FROM staged_doc_updates WHERE doc_id = ?", (row["doc_id"],))
                db.execute("DELETE FROM staged_docs WHERE doc_id = ?", (row["doc_id"],))

    @staticmethod
    def _stored(db, *, owner_id=None, path=None, doc_id=None):
        if doc_id is not None:
            row = db.execute("SELECT * FROM staged_docs WHERE doc_id = ?", (doc_id,)).fetchone()
        else:
            row = db.execute("SELECT * FROM staged_docs WHERE owner_id = ? AND path = ?", (owner_id, path)).fetchone()
        if not row:
            return None, []
        updates = db.execute("SELECT seq, data FROM staged_doc_updates WHERE doc_id = ? ORDER BY seq",
                             (row["doc_id"],)).fetchall()
        return row, updates

    def _load_into_worker(self, row, updates):
        return self.bridge.load(row["doc_id"], row["snapshot"], [u["data"] for u in updates], row["disk_text"])

    def _entry_from_db(self, owner_id, file_path):
        """A staged file known to the database but not to this process (e.g. after a worker restart)."""
        with store.database() as db:
            row, updates = self._stored(db, owner_id=owner_id, path=file_path)
        if row is None:
            return None
        loaded = self._load_into_worker(row, updates)
        return StagedFile(
            owner_id=row["owner_id"], vm_id=row["vm_id"], path=row["path"], doc_id=row["doc_id"],
            file_id=row["file_id"], disk_etag=row["disk_etag"], disk_resource_id=row["disk_resource_id"],
            dirty=bool(loaded["dirty"]), chunked=bool(row["chunked"]), length=loaded["length"],
            next_seq=(updates[-1]["seq"] + 1) if updates else 1,
            stored_updates=len(updates), stored_bytes=sum(len(u["data"]) for u in updates),
        )

    def _doc_call(self, entry, method, *args, **kwargs):
        """Call the worker about this document, loading it from the database if the worker lost it."""
        try:
            return method(entry.doc_id, *args, **kwargs)
        except MissingDoc:
            with store.database() as db:
                row, updates = self._stored(db, doc_id=entry.doc_id)
            if row is None:
                raise RequestError("스테이징된 문서를 찾을 수 없습니다. 파일을 다시 여세요.", STALE_DOC_STATUS) from None
            self._load_into_worker(row, updates)
            return method(entry.doc_id, *args, **kwargs)

    def recover_orphaned_staging(self):
        """After a restart nobody is attached any more: write unsaved staged text to disk, then unstage."""
        flushed = 0
        try:
            with store.database() as db:
                legacy = db.execute("SELECT * FROM staged_files").fetchall()
                docs = db.execute("SELECT doc_id FROM staged_docs").fetchall()
        except Exception:
            return 0
        # documents staged by the earlier Automerge implementation: their full text was stored
        for row in legacy:
            if row["dirty"]:
                try:
                    runtime.write_text_force(row["vm_id"], row["path"], row["staged_text"], file_id=row["file_id"],
                                             etag=row["disk_etag"], resource_id=row["disk_resource_id"])
                    flushed += 1
                except RequestError:
                    pass
            with store.database() as db:
                db.execute("DELETE FROM staged_files WHERE owner_id = ? AND path = ?", (row["owner_id"], row["path"]))
        for item in docs:
            with store.database() as db:
                row, updates = self._stored(db, doc_id=item["doc_id"])
            if row is None:
                continue
            try:
                self._load_into_worker(row, updates)
                text = self.bridge.text(row["doc_id"])
                self.bridge.drop(row["doc_id"])
                if text != row["disk_text"]:
                    runtime.write_text_force(row["vm_id"], row["path"], text, file_id=row["file_id"],
                                             etag=row["disk_etag"], resource_id=row["disk_resource_id"])
                    flushed += 1
            except RequestError:
                pass
            self._delete_rows(row["owner_id"], row["path"])
        with store.database() as db:
            db.execute("DELETE FROM staged_doc_updates WHERE doc_id NOT IN (SELECT doc_id FROM staged_docs)")
        return flushed

    # ------------------------------------------------------------------ clients and presence

    def register_client(self, owner_id, session_id, actor):
        room = self._room(owner_id)
        q = queue.Queue(maxsize=256)
        with room.lock:
            room.clients[session_id] = {"queue": q, "actor": actor}
            snapshot = self._room_snapshot_locked(room)
            joined = self._clients_event_locked(room)
            # Clients that were already connected only received their own snapshot, so tell them.
            # Events are queued while the room lock is held so that every client sees them in the
            # order the room state changed.
            self._broadcast(owner_id, joined, exclude_session=session_id)
        return q, snapshot

    def unregister_client(self, owner_id, session_id):
        room = self._room(owner_id)
        events = []
        with room.lock:
            room.clients.pop(session_id, None)
            for path in list(room.files.keys()):
                entry = room.files.get(path)
                if not entry or session_id not in entry.active_sessions:
                    continue
                actor = entry.active_sessions.pop(session_id, None)
                entry.cursors.pop(session_id, None)
                if not entry.active_sessions:
                    ev = self._flush_and_unstage_locked(room, path, actor, reason="zero_users")
                    events.append(ev)
                else:
                    events.append({
                        "type": "stage_presence",
                        "path": path,
                        "collaborators": entry.collaborators(),
                        "activeCount": len(entry.active_sessions),
                    })
            left = self._clients_event_locked(room)
            for ev in events:
                self._broadcast(owner_id, ev)
            self._broadcast(owner_id, left)
        return events

    @staticmethod
    def _clients_locked(room):
        return [
            {
                "sessionId": sid,
                "email": info["actor"].get("email", ""),
                "nickname": info["actor"].get("nickname", ""),
                "handle": info["actor"].get("handle", info["actor"].get("nickname", "")),
                "kind": info["actor"].get("kind", "browser"),
            }
            for sid, info in room.clients.items()
        ]

    def _clients_event_locked(self, room):
        return {"type": "workspace_clients", "collaborators": self._clients_locked(room)}

    def _room_snapshot_locked(self, room):
        return {
            "type": "workspace_init",
            "ownerId": room.owner_id,
            "collaborators": self._clients_locked(room),
            "stagedFiles": [
                {
                    "path": entry.path,
                    "dirty": entry.dirty,
                    "collaborators": entry.collaborators(),
                    "activeCount": len(entry.active_sessions),
                }
                for entry in room.files.values()
            ],
        }

    def set_pointer_subscription(self, owner_id, session_id, enabled):
        room = self._room(owner_id)
        with room.lock:
            info = room.clients.get(session_id)
            if info is not None:
                info["pointers"] = bool(enabled)

    def relay_pointer(self, owner_id, session_id, actor, data):
        """Forward a mouse position to the workspace's other subscribed clients. Never stored, and
        dropped instead of queued when a client is behind, so it cannot push out document events."""
        event = pointer_event(session_id, actor, data)
        if event is None:
            return False
        room = self._room(owner_id)
        with room.lock:
            targets = [info["queue"] for sid, info in room.clients.items()
                       if sid != session_id and info.get("pointers", True)]
        for q in targets:
            if q.qsize() < POINTER_QUEUE_LIMIT:
                try:
                    q.put_nowait(event)
                except queue.Full:
                    pass
        return True

    def _broadcast(self, owner_id, event, *, exclude_session=None):
        room = self._room(owner_id)
        with room.lock:
            targets = [
                (sid, info["queue"])
                for sid, info in room.clients.items()
                if sid != exclude_session
            ]
        for sid, q in targets:
            try:
                q.put_nowait(event)
            except queue.Full:
                # Drop the oldest event to make room. Documents travel as incremental updates, so a
                # dropped stage_patch leaves that client behind: flag it to re-attach its files.
                with room.lock:
                    info = room.clients.get(sid)
                    if info is not None:
                        info["overflowed"] = True
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    q.put_nowait(event)
                except queue.Full:
                    pass


    def take_overflow(self, owner_id, session_id):
        """True once after events to this client were dropped because its queue was full: its copies
        of staged documents may lack updates, so it must re-attach them."""
        room = self._room(owner_id)
        with room.lock:
            info = room.clients.get(session_id)
            if info and info.get("overflowed"):
                info["overflowed"] = False
                return True
        return False

    # ------------------------------------------------------------------ staged files

    def list_staged(self, owner_id):
        room = self._room(owner_id)
        with room.lock:
            items = [
                {
                    "path": entry.path,
                    "dirty": entry.dirty,
                    "activeCount": len(entry.active_sessions),
                    "collaborators": entry.collaborators(),
                    "length": entry.length,
                }
                for entry in sorted(room.files.values(), key=lambda x: x.path)
            ]
            clients = self._clients_locked(room)
        return {"stagedFiles": items, "connectedClients": clients}

    def get_staged_text_if_any(self, owner_id, path):
        norm = runtime.path(path)
        room = self._room(owner_id)
        with room.lock:
            entry = room.files.get(norm)
            if entry:
                return self._doc_call(entry, self.bridge.text)
        return None

    def read_effective_text(self, owner_id, vm_id, path):
        staged = self.get_staged_text_if_any(owner_id, path)
        if staged is not None:
            return staged
        return runtime.read_text(vm_id, path)["text"]

    def _ensure_staged_locked(self, room: WorkspaceRoom, workspace: dict, file_path: str):
        entry = room.files.get(file_path)
        if entry is not None:
            return entry
        entry = self._entry_from_db(room.owner_id, file_path)
        if entry is not None:
            room.files[file_path] = entry
            return entry

        vm_id = workspace["vm_id"]
        data = runtime.read_text_any(vm_id, file_path, max_bytes=COLLAB_TEXT_LIMIT)
        text = data["text"]
        if len(text.encode("utf-8")) > COLLAB_TEXT_LIMIT:
            raise too_large_error()
        retired = room.retired.pop(file_path, None)
        created = None
        doc_id = None
        if retired is not None:
            try:
                # the same document as the last staging, moved on to whatever is on disk now
                created = self.bridge.resume(retired[0], retired[1], text)
                doc_id = retired[0]
            except RequestError:
                created = None
        if created is None:
            doc_id = uuid.uuid4().hex
            created = self.bridge.create(doc_id, text)
        entry = StagedFile(
            owner_id=room.owner_id,
            vm_id=vm_id,
            path=file_path,
            doc_id=doc_id,
            file_id=data.get("fileId") or uuid.uuid4().hex,
            disk_etag=data.get("etag") or runtime.digest(text),
            disk_resource_id=data.get("resourceId") or "",
            dirty=False,
            chunked=bool(data.get("chunked")),
            length=created["length"],
        )
        self._write_row(entry, disk_text=text, snapshot=created["state"])
        room.files[file_path] = entry
        return entry

    def _presence_event(self, entry):
        return {
            "type": "stage_presence",
            "path": entry.path,
            "collaborators": entry.collaborators(),
            "activeCount": len(entry.active_sessions),
        }

    def open_file(self, workspace, path, session_id, actor, *, attach=True, include_doc=False):
        """Stage the file (if needed) and attach the session. Browsers get the Yjs state
        (include_doc); tools such as MCP agents get the text."""
        file_path = runtime.path(path)
        if file_path == "/":
            raise RequestError("열 수 있는 파일 경로를 지정하세요.")
        owner_id = workspace["owner_id"]
        room = self._room(owner_id)
        with room.lock:
            entry = self._ensure_staged_locked(room, workspace, file_path)
            if attach and session_id:
                entry.active_sessions[session_id] = actor
            payload = {
                "path": entry.path,
                "docId": entry.doc_id,
                "dirty": entry.dirty,
                "fileId": entry.file_id,
                "etag": entry.disk_etag,
                "resourceId": entry.disk_resource_id,
                "chunked": entry.chunked,
                "staged": True,
                "length": entry.length,
                "collaborators": entry.collaborators(),
                "activeCount": len(entry.active_sessions),
            }
            if include_doc:
                payload["docBase64"] = self._doc_call(entry, self.bridge.state)
            else:
                payload["text"] = self._doc_call(entry, self.bridge.text)
            if attach and session_id:
                self._broadcast(owner_id, self._presence_event(entry))
        return payload

    def _patch_event(self, entry, update, session_id, actor, cursor_line=None):
        return {
            "type": "stage_patch",
            "path": entry.path,
            "docId": entry.doc_id,
            "update": update,
            "dirty": entry.dirty,
            "originSessionId": session_id,
            "actor": actor,
            "cursorLine": cursor_line,
            "collaborators": entry.collaborators(),
            "activeCount": len(entry.active_sessions),
        }

    def edit_file(
        self, workspace, path, session_id, actor,
        *, update=None, doc_id=None, new_text=None, cursor_line=None,
        auto_unstage_if_zero=True, include_text=False,
    ):
        """Apply a client's Yjs update (``update``, for document ``doc_id``) or replace the whole text
        (``new_text``). The update is stored and relayed to the other sessions as it is."""
        file_path = runtime.path(path)
        owner_id = workspace["owner_id"]
        room = self._room(owner_id)
        unstage_event = None
        with room.lock:
            entry = self._ensure_staged_locked(room, workspace, file_path)
            if new_text is not None:
                if not isinstance(new_text, str):
                    raise RequestError("편집할 텍스트 형식이 올바르지 않습니다.")
                res = self._doc_call(entry, self.bridge.update_text, new_text)
                applied = res.get("update")
            else:
                if not isinstance(update, str) or not update:
                    raise RequestError("편집 내용(Yjs update)이 필요합니다.")
                if doc_id is not None and doc_id != entry.doc_id:
                    raise RequestError("파일이 서버에서 다시 열려 편집 문서를 다시 맞춥니다.", STALE_DOC_STATUS)
                res = self._doc_call(entry, self.bridge.apply, update, doc_id)
                applied = update
            entry.dirty = bool(res["dirty"])
            entry.length = res["length"]
            if session_id and session_id in entry.active_sessions and valid_cursor(cursor_line, None):
                entry.cursors[session_id] = {"line": cursor_line, "col": None}
            if applied:
                self._append_update(entry, applied)
            if res.get("missing"):
                # It builds on changes this server never got: the sender must re-attach and send them.
                raise RequestError("편집 기록이 서버와 어긋나 문서를 다시 맞춥니다.", STALE_DOC_STATUS)
            if applied:
                self._broadcast(owner_id, self._patch_event(entry, applied, session_id, actor, cursor_line))

            auto_saved = unstaged = False
            text = self._doc_call(entry, self.bridge.text) if include_text else None
            if auto_unstage_if_zero and not entry.active_sessions:
                unstage_event = self._flush_and_unstage_locked(room, file_path, actor, reason="zero_users")
                auto_saved = bool(unstage_event.get("autoSaved"))
                unstaged = True
                self._broadcast(owner_id, unstage_event)
            result = {
                "path": file_path,
                "docId": entry.doc_id,
                "dirty": False if unstaged else entry.dirty,
                "length": entry.length,
                "activeCount": 0 if unstaged else len(entry.active_sessions),
                "autoSaved": auto_saved,
                "unstaged": unstaged,
                "etag": unstage_event.get("etag", entry.disk_etag) if unstage_event else entry.disk_etag,
                "resourceId": unstage_event.get("resourceId", entry.disk_resource_id) if unstage_event else entry.disk_resource_id,
            }
            if text is not None:
                result["text"] = text
        return result

    def update_cursor(self, owner_id, path, session_id, actor, cursor_line, cursor_col=None):
        file_path = runtime.path(path)
        room = self._room(owner_id)
        if not valid_cursor(cursor_line, cursor_col):
            return
        with room.lock:
            entry = room.files.get(file_path)
            if not entry or session_id not in entry.active_sessions:
                return
            cursor = {"line": cursor_line, "col": cursor_col}
            if entry.cursors.get(session_id) == cursor:
                return
            entry.cursors[session_id] = cursor
            self._broadcast(owner_id, self._presence_event(entry), exclude_session=session_id)

    def _write_to_disk_locked(self, entry):
        """Write the staged text to the VM and make it the document's new disk text."""
        text = self._doc_call(entry, self.bridge.text)
        res = runtime.write_text_force(
            entry.vm_id, entry.path, text,
            file_id=entry.file_id, etag=entry.disk_etag, resource_id=entry.disk_resource_id,
        )
        entry.disk_etag = res["etag"]
        if res.get("fileId"):
            entry.file_id = res["fileId"]
        entry.disk_resource_id = res["resourceId"]
        entry.chunked = bool(res.get("chunked", entry.chunked))
        self._doc_call(entry, self.bridge.saved)
        entry.dirty = False
        return text

    def _unstage_locked(self, room, entry):
        """Drop a staged document; keep its state so a later staging continues it."""
        try:
            room.retire(entry.doc_id, entry.path, self._doc_call(entry, self.bridge.state))
            self.bridge.drop(entry.doc_id)
        except RequestError:
            pass
        room.files.pop(entry.path, None)
        self._delete_rows(room.owner_id, entry.path)

    def save_file(self, workspace, path, actor):
        file_path = runtime.path(path)
        owner_id = workspace["owner_id"]
        room = self._room(owner_id)
        saved_event = None
        unstage_event = None
        with room.lock:
            entry = room.files.get(file_path) or self._entry_from_db(owner_id, file_path)
            if entry is not None:
                room.files[file_path] = entry
                text = self._write_to_disk_locked(entry)
                still_staged = len(entry.active_sessions) > 0
                if still_staged:
                    self._write_row(entry, disk_text=text, snapshot=self._doc_call(entry, self.bridge.state))
                else:
                    self._unstage_locked(room, entry)
                    unstage_event = {
                        "type": "file_unstaged",
                        "path": file_path,
                        "autoSaved": False,
                        "reason": "saved_zero_users",
                        "etag": entry.disk_etag,
                        "fileId": entry.file_id,
                        "resourceId": entry.disk_resource_id,
                    }
                saved_event = {
                    "type": "file_saved",
                    "path": file_path,
                    "etag": entry.disk_etag,
                    "fileId": entry.file_id,
                    "resourceId": entry.disk_resource_id,
                    "chunked": entry.chunked,
                    "dirty": False,
                    "staged": still_staged,
                    "actor": actor,
                }
                result = {
                    "path": file_path,
                    "etag": entry.disk_etag,
                    "fileId": entry.file_id,
                    "resourceId": entry.disk_resource_id,
                    "chunked": entry.chunked,
                    "dirty": False,
                    "staged": still_staged,
                }
            else:
                info = runtime.workspace(workspace["vm_id"], "stat", file_path)
                result = {
                    "path": file_path,
                    "etag": info.get("resourceId", ""),
                    "fileId": "",
                    "resourceId": info.get("resourceId", ""),
                    "dirty": False,
                    "staged": False,
                }
            if saved_event:
                self._broadcast(owner_id, saved_event)
            if unstage_event:
                self._broadcast(owner_id, unstage_event)
        return result

    def _flush_and_unstage_locked(self, room: WorkspaceRoom, file_path: str, actor, *, reason="zero_users"):
        entry = room.files.get(file_path)
        if entry is None:
            self._delete_rows(room.owner_id, file_path)
            return {"type": "file_unstaged", "path": file_path, "autoSaved": False, "reason": reason}
        auto_saved = False
        if entry.dirty:
            self._write_to_disk_locked(entry)
            auto_saved = True
        self._unstage_locked(room, entry)
        return {
            "type": "file_unstaged",
            "path": file_path,
            "autoSaved": auto_saved,
            "reason": reason,
            "actor": actor,
            "etag": entry.disk_etag,
            "fileId": entry.file_id,
            "resourceId": entry.disk_resource_id,
        }

    def close_file(self, workspace, path, session_id, actor=None):
        file_path = runtime.path(path)
        owner_id = workspace["owner_id"]
        room = self._room(owner_id)
        event = None
        result = {"path": file_path, "activeCount": 0, "autoSaved": False, "unstaged": False}
        with room.lock:
            entry = room.files.get(file_path)
            if entry:
                entry.active_sessions.pop(session_id, None)
                entry.cursors.pop(session_id, None)
                if len(entry.active_sessions) == 0:
                    event = self._flush_and_unstage_locked(room, file_path, actor, reason="zero_users")
                    result = {
                        "path": file_path,
                        "activeCount": 0,
                        "autoSaved": event.get("autoSaved", False),
                        "unstaged": True,
                        "etag": event.get("etag", ""),
                        "resourceId": event.get("resourceId", ""),
                    }
                else:
                    event = self._presence_event(entry)
                    result = {
                        "path": file_path,
                        "activeCount": len(entry.active_sessions),
                        "autoSaved": False,
                        "unstaged": False,
                    }
            if event:
                self._broadcast(owner_id, event)
        return result

    def mutate_fs(self, workspace, actor, operation, path, **kwargs):
        file_path = runtime.path(path)
        owner_id = workspace["owner_id"]
        vm_id = workspace["vm_id"]
        room = self._room(owner_id)

        if operation == "mkdir":
            res = runtime.workspace(vm_id, "mkdir", file_path, requestId=uuid.uuid4().hex)
            self._broadcast(owner_id, {"type": "fs_event", "action": "mkdir", "path": file_path, "actor": actor})
            return res

        if operation == "write":
            text = kwargs.get("text")
            if not isinstance(text, str):
                raise RequestError("저장할 텍스트가 필요합니다.")
            if kwargs.get("create"):
                if len(text.encode("utf-8")) > runtime.FILE_LIMIT:
                    raise RequestError("파일 크기는 128 KiB까지 지원합니다.", 413)
                runtime.ensure_parent_directory(vm_id, file_path)
                res = runtime.workspace(
                    vm_id, "write", file_path,
                    requestId=uuid.uuid4().hex, content=runtime.b64(text.encode("utf-8")),
                    create=True, overwrite=False,
                )
                self._broadcast(owner_id, {"type": "fs_event", "action": "create", "path": file_path, "actor": actor})
                return res
            # A staged file: change the shared document (everyone sees it), then save it.
            with room.lock:
                entry = room.files.get(file_path) or self._entry_from_db(owner_id, file_path)
                if entry is not None:
                    room.files[file_path] = entry
                    res = self._doc_call(entry, self.bridge.update_text, text)
                    entry.dirty = bool(res["dirty"])
                    entry.length = res["length"]
                    if res.get("update"):
                        self._append_update(entry, res["update"])
                        self._broadcast(owner_id, self._patch_event(entry, res["update"], None, actor))
            if entry is not None:
                return self.save_file(workspace, file_path, actor)
            saved = runtime.write_text_force(
                vm_id, file_path, text,
                file_id=kwargs.get("fileId"), etag=kwargs.get("etag"),
                resource_id=kwargs.get("resourceId"),
            )
            self._broadcast(owner_id, {
                "type": "file_saved",
                "path": file_path,
                "etag": saved["etag"],
                "fileId": saved.get("fileId", ""),
                "resourceId": saved.get("resourceId", ""),
                "dirty": False,
                "staged": False,
                "actor": actor,
            })
            return saved

        if operation == "rename":
            target = runtime.path(kwargs.get("target"))
            resource_id = kwargs.get("resourceId")
            if not isinstance(resource_id, str) or not resource_id:
                resource_id = runtime.workspace(vm_id, "stat", file_path)["resourceId"]
            res = runtime.workspace(
                vm_id, "rename", file_path,
                requestId=uuid.uuid4().hex, resourceId=resource_id, target=target,
            )
            prefix = file_path.rstrip("/") + "/"
            with room.lock:
                room.forget(file_path, children=True)
                room.forget(target, children=True)
                moved = {}
                for k in list(room.files.keys()):
                    if k == file_path or k.startswith(prefix):
                        item = room.files.pop(k)
                        item.path = target + k[len(file_path):]
                        moved[item.path] = item
                room.files.update(moved)
                with store.database() as db:
                    rows = db.execute(
                        "SELECT doc_id, path FROM staged_docs WHERE owner_id = ? AND (path = ? OR path LIKE ?)",
                        (owner_id, file_path, prefix + "%"),
                    ).fetchall()
                    for row in rows:
                        db.execute("UPDATE staged_docs SET path = ?, updated_at = unixepoch() WHERE doc_id = ?",
                                   (target + row["path"][len(file_path):], row["doc_id"]))
                self._broadcast(owner_id, {
                    "type": "fs_event", "action": "rename",
                    "path": file_path, "target": target, "actor": actor,
                })
            return res | {"target": target}

        if operation == "delete":
            resource_id = kwargs.get("resourceId")
            if not isinstance(resource_id, str) or not resource_id:
                resource_id = runtime.workspace(vm_id, "stat", file_path)["resourceId"]
            res = runtime.workspace(
                vm_id, "delete", file_path,
                requestId=uuid.uuid4().hex, resourceId=resource_id,
                recursive=bool(kwargs.get("recursive", False)),
            )
            prefix = file_path.rstrip("/") + "/"
            with room.lock:
                for k in list(room.files.keys()):
                    if k == file_path or k.startswith(prefix):
                        gone = room.files.pop(k, None)
                        if gone is not None:
                            try:
                                self.bridge.drop(gone.doc_id)
                            except RequestError:
                                pass
                room.forget(file_path, children=True)
                self._delete_rows(owner_id, file_path, children=True)
                self._broadcast(owner_id, {"type": "fs_event", "action": "delete", "path": file_path, "actor": actor})
            return res

        raise RequestError("지원하지 않는 파일 작업입니다.")


staging = StagingManager()
