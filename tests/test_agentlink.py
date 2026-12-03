import base64
import json
import queue
import secrets
import shutil
import struct
import subprocess
import threading
import time
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from qnb import agentlink, editorctx, mcp_server
from qnb.agentlink import LinkError

ROOT = Path(__file__).resolve().parents[1]
ACCOUNT = {"id": 7, "email": "alice@example.test"}
WORKSPACE = {"owner_id": 7, "owner_email": "alice@example.test", "vm_id": 1900000000, "shared": False}
ACTOR = {"accountId": 7, "email": "alice@example.test", "nickname": "alice", "kind": "mcp"}
SESSION_HASH = "cookie-hash-a"
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64 + b"\xff\xd9"


def client_keypair():
    private = ec.generate_private_key(ec.SECP256R1())
    public = private.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return private, public


def handshake(tickets=None, account_id=7, session_hash=SESSION_HASH):
    tickets = tickets or agentlink.TicketStore()
    issued = tickets.issue(account_id, 7, session_hash)
    private, public = client_keypair()
    nonce = secrets.token_bytes(16)
    hello = {"v": 1, "type": "hello", "ticket": issued["ticket"], "clientKey": agentlink.b64e(public),
             "clientNonce": agentlink.b64e(nonce)}
    welcome, server, _ = agentlink.server_handshake(hello, tickets, account_id, session_hash)
    client = agentlink.client_handshake(issued["ticket"], agentlink.b64d(issued["secret"]), welcome, private, public, nonce)
    return server, client


class Reset(unittest.TestCase):
    def setUp(self):
        agentlink.hub.reset_for_tests()
        agentlink.tickets.reset_for_tests()
        editorctx.hub.reset_for_tests()

    def tearDown(self):
        for sid in list(mcp_server.hub._sessions):
            mcp_server.hub.close_session(sid)
        agentlink.hub.reset_for_tests()
        editorctx.hub.reset_for_tests()


class CryptoTests(unittest.TestCase):
    def test_round_trip_both_directions_with_attachment(self):
        server, client = handshake()
        msg, att = server.open(client.seal({"type": "event", "x": "한글"}, b"\x00\x01binary"))
        self.assertEqual(msg, {"type": "event", "x": "한글"})
        self.assertEqual(att, b"\x00\x01binary")
        self.assertEqual(client.open(server.seal({"type": "ready"}))[0], {"type": "ready"})

    def test_ciphertext_does_not_contain_plaintext(self):
        _, client = handshake()
        frame = client.seal({"type": "event", "event": {"kind": "selection", "path": "/secret_plan.py"}})
        self.assertNotIn(b"secret_plan", frame)
        self.assertNotIn(b"selection", frame)

    def test_replay_reorder_tamper_and_reflection_are_rejected(self):
        server, client = handshake()
        first, second = client.seal({"n": 1}), client.seal({"n": 2})
        with self.assertRaises(LinkError):
            server.open(second)                      # reordered
        server.open(first)
        with self.assertRaises(LinkError):
            server.open(first)                       # replayed
        tampered = bytearray(second)
        tampered[-1] ^= 1
        with self.assertRaises(LinkError):
            server.open(bytes(tampered))
        server2, client2 = handshake()
        with self.assertRaises(LinkError):
            server2.open(server2.seal({"n": 1}))     # a server frame reflected back
        with self.assertRaises(LinkError):
            server2.open("plaintext")                # text frames after the handshake

    def test_other_sessions_keys_do_not_work(self):
        server_a, _ = handshake()
        _, client_b = handshake()
        with self.assertRaises(LinkError):
            server_a.open(client_b.seal({"n": 1}))

    def test_tickets_are_single_use_bound_and_expiring(self):
        tickets = agentlink.TicketStore()
        issued = tickets.issue(7, 7, SESSION_HASH)
        with self.assertRaises(LinkError):
            tickets.consume(issued["ticket"], 8, SESSION_HASH)   # other account (and now burnt)
        with self.assertRaises(LinkError):
            tickets.consume(issued["ticket"], 7, SESSION_HASH)
        issued = tickets.issue(7, 7, SESSION_HASH)
        with self.assertRaises(LinkError):
            tickets.consume(issued["ticket"], 7, "other-cookie")
        short = agentlink.TicketStore(ttl=0.01)
        issued = short.issue(7, 7, SESSION_HASH)
        time.sleep(0.03)
        with self.assertRaises(LinkError):
            short.consume(issued["ticket"], 7, SESSION_HASH)

    def test_wrong_ticket_secret_yields_different_keys(self):
        tickets = agentlink.TicketStore()
        issued = tickets.issue(7, 7, SESSION_HASH)
        private, public = client_keypair()
        nonce = secrets.token_bytes(16)
        hello = {"v": 1, "type": "hello", "ticket": issued["ticket"], "clientKey": agentlink.b64e(public),
                 "clientNonce": agentlink.b64e(nonce)}
        welcome, server, _ = agentlink.server_handshake(hello, tickets, 7, SESSION_HASH)
        attacker = agentlink.client_handshake(issued["ticket"], b"\x00" * 32, welcome, private, public, nonce)
        with self.assertRaises(LinkError):
            server.open(attacker.seal({"type": "event"}))

    def test_invalid_public_key_rejected(self):
        tickets = agentlink.TicketStore()
        issued = tickets.issue(7, 7, SESSION_HASH)
        hello = {"v": 1, "type": "hello", "ticket": issued["ticket"], "clientKey": agentlink.b64e(b"\x04" + b"\x01" * 64),
                 "clientNonce": agentlink.b64e(b"\x00" * 16)}
        with self.assertRaises(LinkError):
            agentlink.server_handshake(hello, tickets, 7, SESSION_HASH)


class HubTests(Reset):
    def test_events_track_open_files_and_filter(self):
        hub = agentlink.hub
        hub.attach(7, "tab", 7)
        hub.record_event(7, "tab", {"kind": "file_open", "path": "/a.py"})
        hub.record_event(7, "tab", {"kind": "file_open", "path": "/b.py"})
        hub.record_event(7, "tab", {"kind": "file_focus", "path": "/b.py", "previous": "/a.py"})
        hub.record_event(7, "tab", {"kind": "selection", "path": "/b.py", "cursor": {"line": 2, "column": 3},
                                    "selections": [{"from": {"line": 1, "column": 1}, "to": {"line": 2, "column": 3}, "text": "ab"}]})
        hub.record_event(7, "tab", {"kind": "file_close", "path": "/a.py"})
        self.assertIsNone(hub.record_event(7, "tab", {"kind": "keylogger", "path": "/x"}))
        self.assertIsNone(hub.record_event(7, "other-tab", {"kind": "file_open", "path": "/x"}))
        link = hub.links(7)[0]
        self.assertEqual(link["openFiles"], ["/b.py"])
        self.assertEqual(link["activePath"], "/b.py")
        sel = hub.events(7, kinds={"selection"})["events"]
        self.assertEqual(sel[0]["selections"][0]["text"], "ab")
        self.assertEqual([e["kind"] for e in hub.events(7, path="/a.py")["events"]], ["file_open", "file_close"])
        self.assertEqual(hub.events(8)["events"], [])     # never leaks across accounts

    def test_wait_events_wakes_on_matching_event(self):
        hub = agentlink.hub
        hub.attach(7, "tab", 7)
        since = hub.latest_seq(7)
        threading.Timer(0.05, lambda: hub.record_event(7, "tab", {"kind": "cursor", "path": "/a", "cursor": {"line": 1}})).start()
        threading.Timer(0.10, lambda: hub.record_event(7, "tab", {"kind": "file_open", "path": "/z"})).start()
        start = time.monotonic()
        hub.wait_events(7, since, 3, lambda e: e["kind"] == "file_open")
        self.assertLess(time.monotonic() - start, 2)
        self.assertEqual(hub.events(7, since=since, kinds={"file_open"})["events"][0]["path"], "/z")

    def test_capture_only_answerable_by_asked_tab_with_real_image(self):
        hub = agentlink.hub
        outbox = hub.attach(7, "tab", 7)
        hub.attach(9, "evil", 9)

        def browser():
            while not outbox:
                time.sleep(0.01)
            req = outbox.popleft()
            self.assertFalse(hub.resolve_capture(9, "evil", req["reqId"], {"ok": True, "mime": "image/jpeg"}, JPEG))
            hub.resolve_capture(7, "tab", req["reqId"], {"ok": True, "mime": "image/png", "width": 10, "height": 5}, JPEG)

        threading.Thread(target=browser).start()
        result = hub.request_capture(7, timeout=3)
        self.assertFalse(result["ok"])                    # PNG claimed, JPEG bytes sent
        threading.Thread(target=lambda: (time.sleep(0.05), hub.resolve_capture(
            7, "tab", outbox.popleft()["reqId"], {"ok": True, "mime": "image/jpeg", "width": 10, "height": 5}, JPEG))).start()
        result = hub.request_capture(7, timeout=3)
        self.assertTrue(result["ok"])
        self.assertEqual(result["image"], JPEG)
        self.assertEqual(result["sessionId"], "tab")

    def test_capture_refused_without_tab_or_when_never(self):
        self.assertFalse(agentlink.hub.request_capture(7, timeout=0.1)["ok"])
        agentlink.hub.attach(7, "tab", 7)
        agentlink.hub.set_capture_mode(7, "tab", "never")
        self.assertIn("거부", agentlink.hub.request_capture(7, timeout=0.1)["error"])

    def test_capture_area_rect_and_scope_reach_the_tab_and_back(self):
        hub = agentlink.hub
        outbox = hub.attach(7, "tab", 7)
        self.assertEqual(hub.links(7)[0]["captureScope"], "select")
        hub.set_capture_mode(7, "tab", None, "full")
        hub.set_capture_mode(7, "tab", "always", "sideways")   # an unknown scope is ignored
        self.assertEqual((hub.links(7)[0]["capture"], hub.links(7)[0]["captureScope"]), ("always", "full"))
        seen = []

        def browser():
            while not outbox:
                time.sleep(0.01)
            req = outbox.popleft()
            seen.append(req)
            hub.resolve_capture(7, "tab", req["reqId"], {
                "ok": True, "mime": "image/jpeg", "width": 10, "height": 5,
                "region": {"x": 10, "y": 20, "width": 300, "height": 200, "area": "selection", "extra": 1}}, JPEG)

        threading.Thread(target=browser).start()
        result = hub.request_capture(7, timeout=3, area="editor", rect={"x": 1, "y": 2, "width": 30, "height": 40})
        self.assertEqual((seen[0]["area"], seen[0]["rect"]), ("editor", {"x": 1, "y": 2, "width": 30, "height": 40}))
        self.assertEqual(result["region"], {"x": 10, "y": 20, "width": 300, "height": 200, "area": "selection"})
        threading.Thread(target=browser).start()
        hub.request_capture(7, timeout=3, area="everything")
        self.assertEqual((seen[1]["area"], seen[1]["rect"]), ("auto", None))

    def test_capture_rect_validation(self):
        self.assertIsNone(agentlink.capture_rect(None))
        self.assertEqual(agentlink.capture_rect({"x": 0, "y": 5.7, "width": 100, "height": 80}),
                         {"x": 0, "y": 5, "width": 100, "height": 80})
        for bad in ({"x": 0, "y": 0, "width": 2, "height": 80}, {"x": -1, "y": 0, "width": 20, "height": 20},
                    {"x": 0, "y": 0, "width": 20}, {"x": 0, "y": 0, "width": 20, "height": 20, "z": 1},
                    {"x": True, "y": 0, "width": 20, "height": 20}, [0, 0, 20, 20]):
            with self.assertRaises(ValueError, msg=bad):
                agentlink.capture_rect(bad)

    def test_detach_fails_pending_capture(self):
        agentlink.hub.attach(7, "tab", 7)
        threading.Timer(0.05, lambda: agentlink.hub.detach(7, "tab")).start()
        result = agentlink.hub.request_capture(7, timeout=3)
        self.assertFalse(result["ok"])
        self.assertIn("끊겼", result["error"])


class FakeSocket:
    def __init__(self):
        self.inbox = queue.Queue()
        self.sent = queue.Queue()

    def receive(self, timeout=None):
        try:
            item = self.inbox.get(timeout=timeout)
        except queue.Empty:
            return None
        if item is StopIteration:
            raise agentlink.LinkError("closed")
        return item

    def send(self, data):
        self.sent.put(data)


def tool(name, args, sid="mcp-test"):
    resp, _ = mcp_server.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                         "params": {"name": name, "arguments": args}},
                                        WORKSPACE, ACTOR, mcp_session_id=sid)
    return resp["result"]


class EndToEndTests(Reset):
    """A fake browser drives the real serve() loop; an agent uses the real MCP tools."""

    def connect(self):
        ws = FakeSocket()
        issued = agentlink.tickets.issue(7, 7, SESSION_HASH)
        private, public = client_keypair()
        nonce = secrets.token_bytes(16)
        server = threading.Thread(target=agentlink.serve, args=(ws, ACCOUNT, WORKSPACE, SESSION_HASH, ACTOR),
                                  kwargs={"poll": 0.01}, daemon=True)
        server.start()
        ws.inbox.put(json.dumps({"v": 1, "type": "hello", "ticket": issued["ticket"],
                                 "clientKey": agentlink.b64e(public), "clientNonce": agentlink.b64e(nonce)}))
        welcome = json.loads(ws.sent.get(timeout=3))
        channel = agentlink.client_handshake(issued["ticket"], agentlink.b64d(issued["secret"]), welcome,
                                             private, public, nonce)
        ready, _ = channel.open(ws.sent.get(timeout=3))
        self.assertEqual(ready["type"], "ready")
        return ws, channel, server

    def test_events_context_and_capture_through_mcp(self):
        ws, channel, server = self.connect()
        context = {"path": "/main.py", "cursor": {"line": 4, "column": 2}, "focused": True,
                   "selections": [{"from": {"line": 3, "column": 1}, "to": {"line": 4, "column": 2}, "text": "x = 1\ny"}],
                   "openFiles": ["/main.py"]}
        ws.inbox.put(channel.seal({"type": "events", "events": [
            {"kind": "file_open", "path": "/main.py"},
            {"kind": "selection", "path": "/main.py", "cursor": context["cursor"], "selections": context["selections"]}]}))
        ws.inbox.put(channel.seal({"type": "context", "context": context, "reqId": 1}))
        ack, _ = channel.open(ws.sent.get(timeout=3))
        self.assertEqual(ack["type"], "ack")

        events = json.loads(tool("qnb_editor_events", {"since_seq": 0})["content"][0]["text"])
        kinds = [e["kind"] for e in events["events"]]
        self.assertEqual(kinds, ["link_open", "file_open", "selection"])
        snap = json.loads(tool("qnb_editor_context", {})["content"][0]["text"])
        self.assertEqual(snap["active"]["selections"][0]["text"], "x = 1\ny")
        self.assertEqual(snap["link"]["tabs"][0]["openFiles"], ["/main.py"])

        def browser():
            request, _ = channel.open(ws.sent.get(timeout=5))
            self.assertEqual(request["type"], "capture")
            self.assertEqual(request["format"], "jpeg")
            self.assertEqual((request["area"], request["rect"]), ("auto", None))
            ws.inbox.put(channel.seal({"type": "capture_result", "reqId": request["reqId"], "ok": True,
                                       "mime": "image/jpeg", "width": 640, "height": 400}, JPEG))

        threading.Thread(target=browser, daemon=True).start()
        bad = tool("qnb_capture_screen", {"area": "desk"})
        self.assertTrue(bad["isError"])
        bad = tool("qnb_capture_screen", {"rect": {"x": 0, "y": 0, "width": 1, "height": 1}})
        self.assertTrue(bad["isError"])
        result = tool("qnb_capture_screen", {"max_width": 640, "timeout_seconds": 5})
        self.assertFalse(result["isError"], result)
        image = result["content"][1]
        self.assertEqual(image["type"], "image")
        self.assertEqual(base64.b64decode(image["data"]), JPEG)
        meta = json.loads(result["content"][0]["text"])
        self.assertEqual((meta["width"], meta["height"]), (640, 400))

        ws.inbox.put(StopIteration)
        server.join(3)
        self.assertEqual(agentlink.hub.links(7), [])
        self.assertFalse(editorctx.hub.snapshot(7)["connected"])
        last = json.loads(tool("qnb_editor_events", {"since_seq": 0, "kinds": ["link_close"]})["content"][0]["text"])
        self.assertEqual(last["events"][0]["openFiles"], ["/main.py"])

    def test_bad_frame_closes_link(self):
        ws, channel, server = self.connect()
        ws.inbox.put(b"\x00" * 40)
        server.join(3)
        self.assertFalse(server.is_alive())
        self.assertEqual(agentlink.hub.links(7), [])

    def test_bad_ticket_gets_plaintext_error_only(self):
        ws = FakeSocket()
        private, public = client_keypair()
        ws.inbox.put(json.dumps({"v": 1, "type": "hello", "ticket": "nonexistent-ticket",
                                 "clientKey": agentlink.b64e(public), "clientNonce": agentlink.b64e(b"\x00" * 16)}))
        agentlink.serve(ws, ACCOUNT, WORKSPACE, SESSION_HASH, ACTOR)
        self.assertEqual(json.loads(ws.sent.get(timeout=1))["type"], "error")
        self.assertTrue(ws.sent.empty())

    def test_events_long_poll(self):
        agentlink.hub.attach(7, "tab", 7)
        since = agentlink.hub.latest_seq(7)
        threading.Timer(0.1, lambda: agentlink.hub.record_event(7, "tab", {"kind": "file_close", "path": "/a"})).start()
        out = json.loads(tool("qnb_editor_events", {"since_seq": since, "wait_seconds": 5})["content"][0]["text"])
        self.assertEqual(out["events"][0]["kind"], "file_close")


@unittest.skipUnless(shutil.which("node"), "node is required for the browser interop test")
class BrowserInteropTests(unittest.TestCase):
    """Runs the real browser module (qnb/static/agentlink.js, WebCrypto) against the Python server."""

    SCRIPT = r"""
const link = require(process.argv[1]);
const { clientHello, makeChannel } = link._internal;
const lines = require("node:readline").createInterface({ input: process.stdin });
const it = lines[Symbol.asyncIterator]();
const next = async () => JSON.parse((await it.next()).value);
(async () => {
  const ticket = await next();
  const hs = await clientHello(ticket);
  console.log(JSON.stringify(hs.hello));
  const channel = await hs.finish(await next());
  const fromServer = await channel.open(Buffer.from((await next()).frame, "base64"));
  const frame = await channel.seal({ type: "echo", got: fromServer.message, attachmentLength: fromServer.attachment.length }, new Uint8Array([9, 8, 7]));
  console.log(JSON.stringify({ frame: Buffer.from(frame).toString("base64") }));
  lines.close();
})().catch((err) => { console.error(err); process.exit(1); });
"""

    def test_python_server_and_browser_client_agree(self):
        tickets = agentlink.TicketStore()
        issued = tickets.issue(7, 7, SESSION_HASH)
        proc = subprocess.Popen(["node", "-e", self.SCRIPT, str(ROOT / "qnb/static/agentlink.js")],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            proc.stdin.write(json.dumps(issued) + "\n")
            proc.stdin.flush()
            hello = json.loads(proc.stdout.readline())
            welcome, server, _ = agentlink.server_handshake(hello, tickets, 7, SESSION_HASH)
            proc.stdin.write(json.dumps(welcome) + "\n")
            frame = server.seal({"type": "capture", "reqId": "cap-1", "note": "한글"}, b"\x01\x02")
            proc.stdin.write(json.dumps({"frame": base64.b64encode(frame).decode()}) + "\n")
            proc.stdin.flush()
            reply = json.loads(proc.stdout.readline())
            message, attachment = server.open(base64.b64decode(reply["frame"]))
        finally:
            proc.stdin.close()
            proc.wait(10)
            stderr = proc.stderr.read()
            proc.stdout.close()
            proc.stderr.close()
        self.assertEqual(proc.returncode, 0, stderr)
        self.assertEqual(message, {"type": "echo", "got": {"type": "capture", "reqId": "cap-1", "note": "한글"},
                                   "attachmentLength": 2})
        self.assertEqual(attachment, bytes([9, 8, 7]))


if __name__ == "__main__":
    unittest.main()
