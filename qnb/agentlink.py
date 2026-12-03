"""Encrypted browser ↔ backend link that lets a user's MCP agents follow and see their IDE.

Every IDE tab opens one WebSocket to ``/api/agentlink/ws`` and streams interaction events over it
(file opened / closed / focused, cursor moves, drag selections, scrolling, window focus) plus the
full editor-context snapshot kept by :mod:`qnb.editorctx`. The backend keeps a per-account event
log that MCP tools read, and can ask a tab to capture what is on screen and send the picture back.

Wire protocol ``qnb-agentlink/1`` (everything after the handshake is encrypted):

1. ``POST /api/agentlink/ticket`` (session cookie, same origin) returns a single-use ticket id and a
   32-byte secret that live for :data:`TICKET_TTL` seconds and are bound to the account, the
   workspace and the login session.
2. The tab opens the WebSocket (cookie again) and sends a JSON text frame
   ``{"v": 1, "type": "hello", "ticket", "clientKey", "clientNonce"}`` with an ephemeral P-256
   public key (raw, uncompressed, base64url) and 16 random bytes.
3. The server answers ``{"v": 1, "type": "welcome", "serverKey", "serverNonce", "sessionId"}``
   with its own ephemeral key. Both sides compute the ECDH secret and derive 64 bytes with
   HKDF-SHA256 (salt = ticket secret, info = SHA-256 of the transcript), split into a
   client→server and a server→client AES-256-GCM key. Mixing in the ticket secret means a party
   that only sees or relays the WebSocket cannot derive the keys.
4. From then on every frame is binary: ``seq (8 bytes, big endian) || AES-GCM(ciphertext+tag)``.
   The nonce is ``direction (1 byte) || 0x000000 || seq``; the associated data binds the protocol
   name, the session id and the direction. ``seq`` must be exactly the next number, so replayed,
   reordered, dropped or reflected frames close the connection. The plaintext is
   ``len(json) (4 bytes) || json || attachment`` so screenshots travel as raw bytes.
5. The server's first encrypted frame is ``{"type": "ready"}`` (key confirmation for the client);
   the client's first frame must decrypt as well, otherwise the server closes the socket.
"""

import base64
import collections
import hashlib
import json
import os
import secrets
import struct
import threading
import time
import uuid

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from . import editorctx

PROTOCOL = "qnb-agentlink/1"
TICKET_TTL = 60.0
MAX_TICKETS_PER_ACCOUNT = 16
MAX_FRAME = 2 * 1024 * 1024           # the app-wide WebSocket message limit (SOCK_SERVER_OPTIONS)
MAX_JSON = 512 * 1024
MAX_IMAGE = MAX_FRAME - 64 * 1024     # room for the JSON header, the sequence number and the tag
MAX_EVENTS = 2000                     # per account
MAX_SEQ = 2 ** 48                     # far below the 2^64 nonce space; reconnect long before
DIR_C2S, DIR_S2C = 1, 2
CAPTURE_FORMATS = {"jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp"}
CAPTURE_AREAS = ("auto", "full", "editor", "sidebar", "visualizer", "terminal")
CAPTURE_SCOPES = ("select", "full")  # what an "auto" capture takes: the part the user drags, or the whole screen
IMAGE_MAGIC = {"image/jpeg": b"\xff\xd8\xff", "image/png": b"\x89PNG\r\n\x1a\n", "image/webp": b"RIFF"}
EVENT_KINDS = ("file_open", "file_close", "file_focus", "cursor", "selection", "scroll",
               "window_focus", "window_blur", "visibility", "view")


class LinkError(Exception):
    """Protocol violation: the connection must be closed."""


def b64e(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64d(text, *, length=None):
    if not isinstance(text, str) or len(text) > 256:
        raise LinkError("잘못된 base64 값입니다.")
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except ValueError as err:
        raise LinkError("잘못된 base64 값입니다.") from err
    if length is not None and len(raw) != length:
        raise LinkError("키 또는 난수의 길이가 올바르지 않습니다.")
    return raw


# ---------------------------------------------------------------- crypto


def transcript_hash(ticket_id, client_key, server_key, client_nonce, server_nonce, session_id):
    h = hashlib.sha256()
    for part in (PROTOCOL.encode(), ticket_id.encode(), client_key, server_key, client_nonce, server_nonce,
                 session_id.encode()):
        h.update(struct.pack(">I", len(part)))
        h.update(part)
    return h.digest()


def derive_keys(shared, secret, transcript):
    okm = HKDF(algorithm=hashes.SHA256(), length=64, salt=secret, info=transcript).derive(shared)
    return okm[:32], okm[32:]


def _nonce(direction, seq):
    return bytes([direction, 0, 0, 0]) + struct.pack(">Q", seq)


def _aad(session_id, direction):
    return PROTOCOL.encode() + b"\x00" + session_id.encode() + bytes([direction])


def pack_plaintext(message, attachment=b""):
    body = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return struct.pack(">I", len(body)) + body + (attachment or b"")


def unpack_plaintext(plain):
    if len(plain) < 4:
        raise LinkError("암호화 프레임이 너무 짧습니다.")
    (size,) = struct.unpack(">I", plain[:4])
    if size > MAX_JSON or 4 + size > len(plain):
        raise LinkError("암호화 프레임의 메시지 길이가 올바르지 않습니다.")
    try:
        message = json.loads(plain[4:4 + size].decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as err:
        raise LinkError("암호화 프레임의 메시지가 JSON이 아닙니다.") from err
    if not isinstance(message, dict):
        raise LinkError("암호화 프레임의 메시지는 객체여야 합니다.")
    return message, plain[4 + size:]


class SecureChannel:
    """One direction pair of AES-256-GCM keys with strict per-direction sequence numbers."""

    def __init__(self, session_id, send_key, recv_key, send_dir, recv_dir):
        self.session_id = session_id
        self._send = AESGCM(send_key)
        self._recv = AESGCM(recv_key)
        self._send_dir, self._recv_dir = send_dir, recv_dir
        self._send_seq = 0
        self._recv_seq = 0
        self._lock = threading.Lock()

    @classmethod
    def server(cls, session_id, c2s, s2c):
        return cls(session_id, s2c, c2s, DIR_S2C, DIR_C2S)

    @classmethod
    def client(cls, session_id, c2s, s2c):
        return cls(session_id, c2s, s2c, DIR_C2S, DIR_S2C)

    def seal(self, message, attachment=b""):
        with self._lock:
            seq = self._send_seq
            if seq >= MAX_SEQ:
                raise LinkError("암호화 순번이 소진되었습니다. 다시 연결하세요.")
            self._send_seq += 1
        sealed = self._send.encrypt(_nonce(self._send_dir, seq), pack_plaintext(message, attachment),
                                    _aad(self.session_id, self._send_dir))
        return struct.pack(">Q", seq) + sealed

    def open(self, frame):
        if not isinstance(frame, (bytes, bytearray)):
            raise LinkError("핸드셰이크 이후에는 암호화된 바이너리 프레임만 허용됩니다.")
        if len(frame) < 8 + 16 or len(frame) > MAX_FRAME:
            raise LinkError("암호화 프레임 크기가 올바르지 않습니다.")
        (seq,) = struct.unpack(">Q", bytes(frame[:8]))
        if seq != self._recv_seq:
            raise LinkError("암호화 프레임 순번이 맞지 않습니다(재전송 또는 순서 뒤바뀜).")
        try:
            plain = self._recv.decrypt(_nonce(self._recv_dir, seq), bytes(frame[8:]), _aad(self.session_id, self._recv_dir))
        except InvalidTag as err:
            raise LinkError("암호화 프레임 인증에 실패했습니다.") from err
        self._recv_seq += 1
        return unpack_plaintext(plain)


def server_handshake(hello, tickets, account_id, session_hash, *, session_id=None):
    """Validate a client hello and return ``(welcome_json, SecureChannel, ticket)``."""
    if not isinstance(hello, dict) or hello.get("v") != 1 or hello.get("type") != "hello":
        raise LinkError("지원하지 않는 핸드셰이크입니다.")
    ticket_id = hello.get("ticket")
    if not isinstance(ticket_id, str) or not 8 <= len(ticket_id) <= 64:
        raise LinkError("티켓이 필요합니다.")
    client_key = b64d(hello.get("clientKey"), length=65)
    client_nonce = b64d(hello.get("clientNonce"), length=16)
    ticket = tickets.consume(ticket_id, account_id, session_hash)
    try:
        peer = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), client_key)
    except ValueError as err:
        raise LinkError("클라이언트 공개키가 P-256 곡선 위의 점이 아닙니다.") from err
    private = ec.generate_private_key(ec.SECP256R1())
    server_key = private.public_key().public_bytes(
        encoding=_serialization().Encoding.X962, format=_serialization().PublicFormat.UncompressedPoint)
    server_nonce = secrets.token_bytes(16)
    session_id = session_id or "al-" + uuid.uuid4().hex[:16]
    shared = private.exchange(ec.ECDH(), peer)
    c2s, s2c = derive_keys(shared, ticket["secret"],
                           transcript_hash(ticket_id, client_key, server_key, client_nonce, server_nonce, session_id))
    welcome = {"v": 1, "type": "welcome", "protocol": PROTOCOL, "serverKey": b64e(server_key),
               "serverNonce": b64e(server_nonce), "sessionId": session_id}
    return welcome, SecureChannel.server(session_id, c2s, s2c), ticket


def client_handshake(ticket_id, secret, welcome, private, client_key, client_nonce):
    """Client half (used by tests and tools); mirrors ``agentlink.js``."""
    server_key = b64d(welcome.get("serverKey"), length=65)
    server_nonce = b64d(welcome.get("serverNonce"), length=16)
    session_id = welcome.get("sessionId")
    peer = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), server_key)
    shared = private.exchange(ec.ECDH(), peer)
    c2s, s2c = derive_keys(shared, secret,
                           transcript_hash(ticket_id, client_key, server_key, client_nonce, server_nonce, session_id))
    return SecureChannel.client(session_id, c2s, s2c)


def _serialization():
    from cryptography.hazmat.primitives import serialization
    return serialization


# ---------------------------------------------------------------- tickets


class TicketStore:
    def __init__(self, ttl=TICKET_TTL):
        self.ttl = ttl
        self._lock = threading.Lock()
        self._tickets = {}

    def issue(self, account_id, workspace_owner_id, session_hash):
        now = time.monotonic()
        ticket_id, secret = secrets.token_urlsafe(18), secrets.token_bytes(32)
        with self._lock:
            self._expire(now)
            mine = sorted((t["issued"], tid) for tid, t in self._tickets.items() if t["account_id"] == account_id)
            for _, tid in mine[:max(0, len(mine) - MAX_TICKETS_PER_ACCOUNT + 1)]:
                self._tickets.pop(tid, None)
            self._tickets[ticket_id] = {"account_id": account_id, "workspace_owner_id": workspace_owner_id,
                                        "session_hash": session_hash, "secret": secret, "issued": now}
        return {"ticket": ticket_id, "secret": b64e(secret), "expiresIn": int(self.ttl), "protocol": PROTOCOL}

    def consume(self, ticket_id, account_id, session_hash):
        now = time.monotonic()
        with self._lock:
            self._expire(now)
            ticket = self._tickets.pop(ticket_id, None)  # single use, even when the checks below fail
        if not ticket or ticket["account_id"] != account_id or not secrets.compare_digest(
                ticket["session_hash"] or "", session_hash or ""):
            raise LinkError("유효하지 않거나 만료된 티켓입니다.")
        return ticket

    def _expire(self, now):
        for tid in [tid for tid, t in self._tickets.items() if now - t["issued"] > self.ttl]:
            self._tickets.pop(tid, None)

    def reset_for_tests(self):
        with self._lock:
            self._tickets.clear()


# ---------------------------------------------------------------- events


def _str(value, limit):
    return value[:limit] if isinstance(value, str) else None


def sanitize_event(raw):
    """Keep only the known fields of a browser event, bounded in size; returns None if unusable."""
    if not isinstance(raw, dict) or raw.get("kind") not in EVENT_KINDS:
        return None
    kind = raw["kind"]
    event = {"kind": kind}
    path = _str(raw.get("path"), 1024)
    if path:
        event["path"] = path
    if kind in ("file_open", "file_close", "file_focus") and not path:
        return None
    if kind == "file_focus" and isinstance(raw.get("previous"), str):
        event["previous"] = raw["previous"][:1024]
    if kind in ("cursor", "selection"):
        cursor = editorctx._position(raw.get("cursor"))
        if cursor:
            event["cursor"] = cursor
    if kind == "selection":
        ctx = editorctx.sanitize({"selections": raw.get("selections")})
        event["selections"] = ctx["selections"]
        event["empty"] = not ctx["selections"]
    if kind == "scroll":
        visible = editorctx.sanitize({"visible": dict(raw.get("visible") or {}, text="")}
                                     if isinstance(raw.get("visible"), dict) else {})["visible"]
        if not visible:
            return None
        event["visible"] = {"fromLine": visible["fromLine"], "toLine": visible["toLine"]}
    if kind == "visibility":
        event["hidden"] = bool(raw.get("hidden"))
    if kind == "view":
        event["view"] = _str(raw.get("view"), 40)
    if kind == "file_open" and raw.get("column") is not None:
        event["column"] = editorctx._int(raw.get("column"), 0, 16)
    return event


class _Pending:
    __slots__ = ("event", "result", "session_id", "account_id")

    def __init__(self, account_id, session_id):
        self.event = threading.Event()
        self.result = None
        self.session_id = session_id
        self.account_id = account_id


class AgentLinkHub:
    """Per-account registry of encrypted IDE links, their event log and pending screen captures."""

    def __init__(self):
        self._cond = threading.Condition()
        self._accounts = {}
        self._pending = {}
        self._listeners = []

    def add_listener(self, callback):
        self._listeners.append(callback)

    def _account(self, account_id):
        acc = self._accounts.get(account_id)
        if acc is None:
            acc = self._accounts[account_id] = {"seq": 0, "events": collections.deque(maxlen=MAX_EVENTS), "links": {}}
        return acc

    # -- connections

    def attach(self, account_id, session_id, workspace_owner_id, actor=None):
        outbox = collections.deque()
        with self._cond:
            acc = self._account(account_id)
            acc["links"][session_id] = {
                "sessionId": session_id, "workspaceOwnerId": workspace_owner_id, "outbox": outbox,
                "connectedAt": time.time(), "lastEventAt": None, "openFiles": [], "activePath": None,
                "capture": "ask", "captureScope": "select", "nickname": (actor or {}).get("nickname"),
            }
        self._record(account_id, session_id, {"kind": "link_open"}, workspace_owner_id)
        return outbox

    def detach(self, account_id, session_id):
        with self._cond:
            acc = self._accounts.get(account_id)
            link = acc["links"].pop(session_id, None) if acc else None
            failed = [rid for rid, p in self._pending.items() if p.session_id == session_id]
        for rid in failed:
            self.resolve_capture(account_id, session_id, rid, {"ok": False, "error": "브라우저 탭과의 연결이 끊겼습니다."})
        if link:
            self._record(account_id, session_id, {"kind": "link_close", "openFiles": link["openFiles"]},
                         link["workspaceOwnerId"])

    def links(self, account_id):
        with self._cond:
            acc = self._accounts.get(account_id)
            return [{k: v for k, v in link.items() if k != "outbox"} for link in (acc["links"].values() if acc else [])]

    # -- events

    def _record(self, account_id, session_id, event, workspace_owner_id=None):
        now = time.time()
        with self._cond:
            acc = self._account(account_id)
            acc["seq"] += 1
            entry = dict(event, seq=acc["seq"], at=round(now, 3), sessionId=session_id)
            if workspace_owner_id is not None:
                entry["workspaceOwnerId"] = workspace_owner_id
            acc["events"].append(entry)
            seq = acc["seq"]
            self._cond.notify_all()
        for callback in list(self._listeners):
            try:
                callback(account_id, seq, entry)
            except Exception:  # pragma: no cover - a listener must not break the link
                pass
        return entry

    def record_event(self, account_id, session_id, raw):
        event = sanitize_event(raw)
        if event is None:
            return None
        with self._cond:
            acc = self._account(account_id)
            link = acc["links"].get(session_id)
            if link is None:
                return None
            link["lastEventAt"] = time.time()
            path = event.get("path")
            if event["kind"] == "file_open" and path not in link["openFiles"]:
                link["openFiles"] = (link["openFiles"] + [path])[-editorctx.MAX_OPEN_FILES:]
            elif event["kind"] == "file_close":
                link["openFiles"] = [p for p in link["openFiles"] if p != path]
                if link["activePath"] == path:
                    link["activePath"] = None
            elif event["kind"] == "file_focus":
                link["activePath"] = path
            owner = link["workspaceOwnerId"]
        return self._record(account_id, session_id, event, owner)

    def sync_open_files(self, account_id, session_id, context):
        """Context snapshots carry the full tab list: keep the link state consistent with it."""
        with self._cond:
            link = (self._accounts.get(account_id) or {"links": {}})["links"].get(session_id)
            if link is None:
                return
            link["openFiles"] = [f["path"] for f in context.get("openFiles", [])]
            if context.get("path"):
                link["activePath"] = context["path"]

    def set_capture_mode(self, account_id, session_id, mode, scope=None):
        with self._cond:
            link = (self._accounts.get(account_id) or {"links": {}})["links"].get(session_id)
            if link is None:
                return
            if mode in ("ask", "always", "never"):
                link["capture"] = mode
            if scope in CAPTURE_SCOPES:
                link["captureScope"] = scope

    def events(self, account_id, *, since=0, kinds=None, path=None, session_id=None, limit=100):
        with self._cond:
            acc = self._accounts.get(account_id)
            items = list(acc["events"]) if acc else []
            latest = acc["seq"] if acc else 0
        oldest = items[0]["seq"] if items else latest + 1
        picked = [e for e in items if e["seq"] > since
                  and (not kinds or e["kind"] in kinds)
                  and (not path or e.get("path") == path)
                  and (not session_id or e["sessionId"] == session_id)]
        truncated = len(picked) > limit
        return {"events": picked[-limit:] if truncated else picked, "latestSeq": latest,
                "truncated": truncated, "gap": since + 1 < oldest and since < latest}

    def latest_seq(self, account_id):
        with self._cond:
            return (self._accounts.get(account_id) or {"seq": 0})["seq"]

    def wait_events(self, account_id, since, timeout, predicate=None):
        deadline = time.monotonic() + max(0.0, timeout)
        with self._cond:
            while True:
                acc = self._accounts.get(account_id)
                if acc and acc["seq"] > since and (
                        predicate is None or any(predicate(e) for e in acc["events"] if e["seq"] > since)):
                    return acc["seq"]
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return acc["seq"] if acc else 0
                self._cond.wait(remaining)

    # -- screen capture

    def _choose_link(self, account_id, session_id):
        with self._cond:
            acc = self._accounts.get(account_id)
            links = dict(acc["links"]) if acc else {}
            if session_id:
                return links.get(session_id)
        if not links:
            return None
        # prefer the tab the user focused last (the editor-context "active" tab)
        active = editorctx.hub.snapshot(account_id, include_visible=False, include_selection=False)["active"]
        if active and active["sessionId"] in links:
            return links[active["sessionId"]]
        return max(links.values(), key=lambda l: (l["lastEventAt"] or 0, l["connectedAt"]))

    def request_capture(self, account_id, *, session_id=None, fmt="jpeg", max_width=1280, quality=0.8, timeout=30.0,
                        area="auto", rect=None):
        """Ask one of this account's tabs for a picture. ``area`` "auto" follows the tab's own setting
        (the user drags the part to send, or the whole screen); "full" or a panel name takes that
        without asking where; ``rect`` (viewport CSS pixels) takes exactly that part."""
        if area not in CAPTURE_AREAS:
            area = "auto"
        link = self._choose_link(account_id, session_id)
        if link is None:
            return {"ok": False, "error": "암호화 링크로 연결된 IDE 탭이 없습니다. 브라우저에서 QNB IDE를 여세요."}
        if link["capture"] == "never":
            return {"ok": False, "error": "사용자가 이 탭에서 에이전트의 화면 캡처를 거부하도록 설정했습니다.",
                    "sessionId": link["sessionId"]}
        req_id = "cap-" + uuid.uuid4().hex[:12]
        pending = _Pending(account_id, link["sessionId"])
        with self._cond:
            self._pending[req_id] = pending
            link["outbox"].append({"type": "capture", "reqId": req_id, "format": fmt,
                                   "maxWidth": max_width, "quality": quality, "area": area, "rect": rect,
                                   "deadlineMs": int(timeout * 1000)})
        self._record(account_id, link["sessionId"], {"kind": "capture_request", "reqId": req_id},
                     link["workspaceOwnerId"])
        if not pending.event.wait(timeout):
            with self._cond:
                self._pending.pop(req_id, None)
            return {"ok": False, "error": "제한 시간 안에 브라우저가 화면을 보내지 않았습니다(사용자가 허용하지 않았을 수 있습니다).",
                    "sessionId": link["sessionId"]}
        return dict(pending.result, sessionId=link["sessionId"])

    def resolve_capture(self, account_id, session_id, req_id, result, image=b""):
        with self._cond:
            pending = self._pending.get(req_id) if isinstance(req_id, str) else None
            # only the tab that was asked may answer, and only for its own account
            if pending is None or pending.account_id != account_id or pending.session_id != session_id:
                return False
            self._pending.pop(req_id, None)
        if result.get("ok"):
            mime = result.get("mime")
            if mime not in IMAGE_MAGIC or not image or len(image) > MAX_IMAGE \
                    or not image.startswith(IMAGE_MAGIC[mime]):
                result = {"ok": False, "error": "브라우저가 보낸 캡처 이미지가 올바르지 않습니다."}
            else:
                result = {"ok": True, "mime": mime, "image": image, "bytes": len(image),
                          "width": editorctx._int(result.get("width"), 1, 16384),
                          "height": editorctx._int(result.get("height"), 1, 16384),
                          "devicePixelRatio": result.get("devicePixelRatio") if isinstance(
                              result.get("devicePixelRatio"), (int, float)) else None,
                          "viewport": result.get("viewport") if isinstance(result.get("viewport"), dict) else None,
                          "region": _region(result.get("region"))}
        else:
            result = {"ok": False, "error": _str(result.get("error"), 300) or "화면 캡처에 실패했습니다.",
                      "denied": bool(result.get("denied"))}
        pending.result = result
        pending.event.set()
        self._record(account_id, session_id, {"kind": "capture_result", "reqId": req_id, "ok": result["ok"]})
        return True

    def reset_for_tests(self):
        with self._cond:
            self._accounts.clear()
            for p in self._pending.values():
                p.result = {"ok": False, "error": "reset"}
                p.event.set()
            self._pending.clear()


def _region(raw):
    """The part of the screen a capture shows, as the tab reports it (viewport CSS pixels)."""
    if not isinstance(raw, dict):
        return None
    region = {key: editorctx._int(raw.get(key), 0, 16384) for key in ("x", "y", "width", "height")}
    region["area"] = raw.get("area") if raw.get("area") in CAPTURE_AREAS + ("selection", "rect") else "full"
    return region


def capture_rect(raw):
    """Validate an agent's ``rect`` argument: {x, y, width, height} in viewport CSS pixels, or None."""
    if raw is None:
        return None
    if not isinstance(raw, dict) or set(raw) - {"x", "y", "width", "height"}:
        raise ValueError("rect는 {x, y, width, height} 객체여야 합니다.")
    out = {}
    for key, low in (("x", 0), ("y", 0), ("width", 8), ("height", 8)):
        value = raw.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= 16384:
            raise ValueError(f"rect.{key}는 {low}~16384 사이의 숫자여야 합니다.")
        out[key] = int(value)
    return out


tickets = TicketStore()
hub = AgentLinkHub()


# ---------------------------------------------------------------- connection loop


def serve(ws, account, workspace, session_hash, actor, *, still_authorized=None, logger=None, poll=0.05,
          handshake_timeout=10.0):
    """Run one encrypted IDE link on an accepted WebSocket until it closes."""
    account_id = account["id"]
    hello_raw = ws.receive(timeout=handshake_timeout)
    try:
        hello = json.loads(hello_raw) if isinstance(hello_raw, str) and len(hello_raw) < 4096 else None
    except (ValueError, RecursionError):
        hello = None
    try:
        welcome, channel, ticket = server_handshake(hello, tickets, account_id, session_hash)
        if ticket["workspace_owner_id"] != workspace["owner_id"]:
            raise LinkError("티켓이 다른 워크스페이스에서 발급되었습니다.")
    except LinkError as err:
        ws.send(json.dumps({"v": 1, "type": "error", "error": str(err)}, ensure_ascii=False))
        return
    session_id = channel.session_id
    ws.send(json.dumps(welcome))
    ws.send(channel.seal({"type": "ready", "sessionId": session_id, "protocol": PROTOCOL,
                          "limits": {"maxImageBytes": MAX_IMAGE, "maxFrameBytes": MAX_FRAME}}))
    outbox = hub.attach(account_id, session_id, workspace["owner_id"], actor)
    check_at = time.monotonic() + 10.0
    try:
        while True:
            while outbox:
                ws.send(channel.seal(outbox.popleft()))
            now = time.monotonic()
            if still_authorized and now >= check_at:
                if not still_authorized():
                    ws.send(channel.seal({"type": "revoked"}))
                    return
                check_at = now + 10.0
            frame = ws.receive(timeout=poll)
            if frame is None:
                continue
            message, attachment = channel.open(frame)
            _dispatch(channel, ws, account_id, session_id, workspace, message, attachment)
    except LinkError as err:
        if logger:
            logger.warning("agentlink %s closed: %s", session_id, err)
    finally:
        hub.detach(account_id, session_id)
        editorctx.hub.remove_session(account_id, session_id)


def _dispatch(channel, ws, account_id, session_id, workspace, message, attachment):
    kind = message.get("type")
    if kind == "ping":
        ws.send(channel.seal({"type": "pong", "t": message.get("t")}))
    elif kind == "event":
        hub.record_event(account_id, session_id, message.get("event"))
    elif kind == "events" and isinstance(message.get("events"), list):
        for event in message["events"][:50]:
            hub.record_event(account_id, session_id, event)
    elif kind == "context":
        res = editorctx.hub.update(account_id, session_id, workspace, message.get("context"))
        hub.sync_open_files(account_id, session_id, editorctx.sanitize(message.get("context")))
        if message.get("reqId") is not None:
            ws.send(channel.seal({"type": "ack", "replyTo": message.get("reqId"), "version": res["version"]}))
    elif kind == "capture_mode":
        hub.set_capture_mode(account_id, session_id, message.get("mode"), message.get("scope"))
    elif kind == "capture_result":
        hub.resolve_capture(account_id, session_id, message.get("reqId"), message, attachment)
    # unknown message types are ignored so newer tabs keep working with an older server
