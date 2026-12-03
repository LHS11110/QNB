"""What each user is looking at in the IDE, shared live with that user's MCP agents.

Every browser tab of the IDE streams a small snapshot over its collab WebSocket whenever the open
file, the cursor, the selection or the scrolled-in code changes. Snapshots are kept per account
(never shared across accounts) and per browser session; the "active" one is the most recently
focused tab. MCP sessions of the same account can read it, long-poll for the next change, or
subscribe to the ``qnb://editor/context`` resource to be notified on every change.
"""

import threading
import time

MAX_TEXT = 64 * 1024          # visible code, selection text
MAX_LINE = 4096
MAX_OPEN_FILES = 100
MAX_SELECTIONS = 20
SESSION_TTL = 6 * 3600        # forget tabs that went silent long ago
RESOURCE_URI = "qnb://editor/context"


def _int(value, low=0, high=10_000_000):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = int(value)
    return value if low <= value <= high else None


def _text(value, limit):
    if not isinstance(value, str):
        return None
    return value if len(value) <= limit else value[:limit]


def _position(value):
    if not isinstance(value, dict):
        return None
    line, column = _int(value.get("line"), 1), _int(value.get("column"), 1)
    if line is None:
        return None
    return {"line": line, "column": column or 1}


def sanitize(raw):
    """Keep only the known fields with bounded sizes; the browser is not trusted."""
    raw = raw if isinstance(raw, dict) else {}
    path = _text(raw.get("path"), 1024)
    ctx = {
        "path": path,
        "name": path.rsplit("/", 1)[-1] if path else None,
        "language": _text(raw.get("language"), 40),
        "cursor": _position(raw.get("cursor")),
        "currentLine": _text(raw.get("currentLine"), MAX_LINE),
        "lineCount": _int(raw.get("lineCount")),
        "dirty": bool(raw.get("dirty")),
        "focused": bool(raw.get("focused")),
        "view": _text(raw.get("view"), 40),
        "cell": _int(raw.get("cell")),
    }
    budget = MAX_TEXT
    selections = []
    for item in (raw.get("selections") or [])[:MAX_SELECTIONS] if isinstance(raw.get("selections"), list) else []:
        start, end = _position(item.get("from") if isinstance(item, dict) else None), \
            _position(item.get("to") if isinstance(item, dict) else None)
        text = _text(item.get("text"), budget) if isinstance(item, dict) else None
        if start is None or end is None or not text:
            continue
        budget -= len(text)
        selections.append({"from": start, "to": end, "text": text,
                           "truncated": isinstance(item.get("text"), str) and len(item["text"]) > len(text)})
        if budget <= 0:
            break
    ctx["selections"] = selections
    visible = raw.get("visible")
    if isinstance(visible, dict) and _int(visible.get("fromLine"), 1) and _int(visible.get("toLine"), 1):
        text = _text(visible.get("text"), MAX_TEXT) or ""
        ctx["visible"] = {"fromLine": _int(visible["fromLine"], 1), "toLine": _int(visible["toLine"], 1), "text": text}
    else:
        ctx["visible"] = None
    files = raw.get("openFiles") if isinstance(raw.get("openFiles"), list) else []
    ctx["openFiles"] = [
        {"path": p, "name": p.rsplit("/", 1)[-1], "active": p == path}
        for p in (_text(f, 1024) for f in files[:MAX_OPEN_FILES]) if p
    ]
    columns = raw.get("columns") if isinstance(raw.get("columns"), list) else []
    ctx["columns"] = [p for p in (_text(c, 1024) for c in columns[:8]) if p]
    return ctx


class EditorContextHub:
    def __init__(self):
        self._lock = threading.Condition()
        self._accounts = {}   # account id -> {"version", "sessions": {sid: entry}}
        self._listeners = []  # callables(account_id, version)

    def add_listener(self, callback):
        self._listeners.append(callback)

    def _account(self, account_id):
        acc = self._accounts.get(account_id)
        if acc is None:
            acc = self._accounts[account_id] = {"version": 0, "sessions": {}}
        return acc

    def update(self, account_id, session_id, workspace, raw):
        ctx = sanitize(raw)
        now = time.time()
        with self._lock:
            acc = self._account(account_id)
            acc["version"] += 1
            previous = acc["sessions"].get(session_id)
            acc["sessions"][session_id] = {
                "sessionId": session_id,
                "workspaceOwnerId": workspace.get("owner_id") if isinstance(workspace, dict) else None,
                "context": ctx,
                "updatedAt": now,
                # a tab that stops being focused keeps its last focus time so "active" stays stable
                "focusedAt": now if ctx["focused"] else (previous or {}).get("focusedAt", 0),
                "version": acc["version"],
            }
            self._expire(acc, now)
            version = acc["version"]
            self._lock.notify_all()
        self._notify(account_id, version)
        return {"version": version}

    def remove_session(self, account_id, session_id):
        with self._lock:
            acc = self._accounts.get(account_id)
            if not acc or session_id not in acc["sessions"]:
                return
            acc["sessions"].pop(session_id, None)
            acc["version"] += 1
            version = acc["version"]
            if not acc["sessions"]:
                # keep the version counter so waiting agents still see a change
                pass
            self._lock.notify_all()
        self._notify(account_id, version)

    def _expire(self, acc, now):
        for sid in [sid for sid, e in acc["sessions"].items() if now - e["updatedAt"] > SESSION_TTL]:
            acc["sessions"].pop(sid, None)

    def _notify(self, account_id, version):
        for callback in list(self._listeners):
            try:
                callback(account_id, version)
            except Exception:  # pragma: no cover - a broken listener must not break editing
                pass

    def snapshot(self, account_id, *, session_id=None, include_visible=True, include_selection=True):
        with self._lock:
            acc = self._accounts.get(account_id) or {"version": 0, "sessions": {}}
            sessions = sorted(acc["sessions"].values(), key=lambda e: (e["focusedAt"], e["updatedAt"]), reverse=True)
            version = acc["version"]
        chosen = next((e for e in sessions if e["sessionId"] == session_id), None) if session_id else \
            (sessions[0] if sessions else None)
        def view(entry):
            ctx = dict(entry["context"])
            if not include_visible:
                ctx.pop("visible", None)
            if not include_selection:
                ctx.pop("selections", None)
            return dict(ctx, sessionId=entry["sessionId"], workspaceOwnerId=entry["workspaceOwnerId"],
                        updatedAt=round(entry["updatedAt"], 3), ageSeconds=round(time.time() - entry["updatedAt"], 1))
        return {
            "version": version,
            "connected": bool(sessions),
            "active": view(chosen) if chosen else None,
            "sessions": [{
                "sessionId": e["sessionId"], "path": e["context"]["path"], "focused": e["context"]["focused"],
                "cursor": e["context"]["cursor"], "updatedAt": round(e["updatedAt"], 3),
                "workspaceOwnerId": e["workspaceOwnerId"],
            } for e in sessions],
        }

    def version(self, account_id):
        with self._lock:
            return (self._accounts.get(account_id) or {"version": 0})["version"]

    def wait(self, account_id, since, timeout):
        """Block until the account's context version exceeds ``since`` (or the timeout passes)."""
        deadline = time.monotonic() + max(0.0, timeout)
        with self._lock:
            while True:
                current = (self._accounts.get(account_id) or {"version": 0})["version"]
                if current > since:
                    return current
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return current
                self._lock.wait(remaining)

    def reset_for_tests(self):
        with self._lock:
            self._accounts.clear()


hub = EditorContextHub()
