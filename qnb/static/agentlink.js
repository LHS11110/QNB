/* Encrypted IDE ↔ backend link for this user's own MCP agents (protocol qnb-agentlink/1).
 *
 * Streams interaction events (file open / close / focus, cursor, drag selection, scroll, window focus)
 * and the editor-context snapshot to the backend, and answers the backend's screen-capture requests.
 * Every frame after the handshake is AES-256-GCM encrypted with keys derived from an ephemeral ECDH
 * P-256 exchange mixed with a single-use ticket secret; see qnb/agentlink.py for the full protocol.
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.QNBAgentLink = api;
})(typeof window !== "undefined" ? window : globalThis, function (root) {
  "use strict";

  const PROTOCOL = "qnb-agentlink/1";
  const DIR_C2S = 1;
  const DIR_S2C = 2;
  const MODE_KEY = "qnb.agentlink.capture";
  const MODES = ["ask", "always", "never"];
  const enc = new TextEncoder();
  const dec = new TextDecoder();
  const subtle = () => root.crypto.subtle;

  /* ---------- encoding ---------- */

  function b64e(bytes) {
    let bin = "";
    for (const b of bytes) bin += String.fromCharCode(b);
    return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  }

  function b64d(text) {
    const bin = atob(String(text).replace(/-/g, "+").replace(/_/g, "/") + "===".slice((text.length + 3) % 4));
    return Uint8Array.from(bin, (c) => c.charCodeAt(0));
  }

  function concat(parts) {
    const out = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
    let at = 0;
    for (const p of parts) { out.set(p, at); at += p.length; }
    return out;
  }

  function u32(n) { const b = new Uint8Array(4); new DataView(b.buffer).setUint32(0, n); return b; }
  function u64(n) { const b = new Uint8Array(8); new DataView(b.buffer).setBigUint64(0, BigInt(n)); return b; }

  /* ---------- crypto (mirrors qnb/agentlink.py) ---------- */

  async function transcriptHash(ticketId, clientKey, serverKey, clientNonce, serverNonce, sessionId) {
    const parts = [enc.encode(PROTOCOL), enc.encode(ticketId), clientKey, serverKey, clientNonce, serverNonce, enc.encode(sessionId)];
    return new Uint8Array(await subtle().digest("SHA-256", concat(parts.flatMap((p) => [u32(p.length), p]))));
  }

  async function deriveKeys(shared, secret, transcript) {
    const ikm = await subtle().importKey("raw", shared, "HKDF", false, ["deriveBits"]);
    const okm = new Uint8Array(await subtle().deriveBits({ name: "HKDF", hash: "SHA-256", salt: secret, info: transcript }, ikm, 512));
    const aes = (raw, usage) => subtle().importKey("raw", raw, { name: "AES-GCM" }, false, [usage]);
    return { c2s: okm.slice(0, 32), s2c: okm.slice(32), aes };
  }

  const nonce = (dir, seq) => concat([new Uint8Array([dir, 0, 0, 0]), u64(seq)]);
  const aad = (sessionId, dir) => concat([enc.encode(PROTOCOL), new Uint8Array([0]), enc.encode(sessionId), new Uint8Array([dir])]);

  function packPlaintext(message, attachment) {
    const body = enc.encode(JSON.stringify(message));
    return concat([u32(body.length), body, attachment || new Uint8Array(0)]);
  }

  function unpackPlaintext(plain) {
    if (plain.length < 4) throw new Error("frame too short");
    const size = new DataView(plain.buffer, plain.byteOffset).getUint32(0);
    if (4 + size > plain.length) throw new Error("bad frame length");
    const message = JSON.parse(dec.decode(plain.subarray(4, 4 + size)));
    return { message, attachment: plain.subarray(4 + size) };
  }

  /* Ordered AES-GCM channel: seq is assigned synchronously, so frames leave in sequence order. */
  async function makeChannel(sessionId, c2sRaw, s2cRaw, { client = true } = {}) {
    const [sendRaw, recvRaw, sendDir, recvDir] = client ? [c2sRaw, s2cRaw, DIR_C2S, DIR_S2C] : [s2cRaw, c2sRaw, DIR_S2C, DIR_C2S];
    const sendKey = await subtle().importKey("raw", sendRaw, { name: "AES-GCM" }, false, ["encrypt"]);
    const recvKey = await subtle().importKey("raw", recvRaw, { name: "AES-GCM" }, false, ["decrypt"]);
    let sendSeq = 0;
    let recvSeq = 0;
    let sendChain = Promise.resolve();
    let recvChain = Promise.resolve();
    return {
      sessionId,
      /* resolves to the sealed frame; frames resolve in the order seal() was called */
      seal(message, attachment) {
        const seq = sendSeq++;
        const plain = packPlaintext(message, attachment);
        const sealed = subtle().encrypt({ name: "AES-GCM", iv: nonce(sendDir, seq), additionalData: aad(sessionId, sendDir) }, sendKey, plain)
          .then((ct) => concat([u64(seq), new Uint8Array(ct)]));
        const ordered = sendChain.then(() => sealed);
        sendChain = ordered.catch(() => {});
        return ordered;
      },
      open(frame) {
        const run = recvChain.then(async () => {
          const bytes = new Uint8Array(frame);
          if (bytes.length < 24) throw new Error("frame too short");
          const seq = Number(new DataView(bytes.buffer, bytes.byteOffset).getBigUint64(0));
          if (seq !== recvSeq) throw new Error("out-of-order or replayed frame");
          const plain = await subtle().decrypt({ name: "AES-GCM", iv: nonce(recvDir, seq), additionalData: aad(sessionId, recvDir) }, recvKey, bytes.subarray(8));
          recvSeq += 1;
          return unpackPlaintext(new Uint8Array(plain));
        });
        recvChain = run.catch(() => {});
        return run;
      },
    };
  }

  async function clientHello(ticket) {
    const pair = await subtle().generateKey({ name: "ECDH", namedCurve: "P-256" }, false, ["deriveBits"]);
    const clientKey = new Uint8Array(await subtle().exportKey("raw", pair.publicKey));
    const clientNonce = root.crypto.getRandomValues(new Uint8Array(16));
    return {
      hello: { v: 1, type: "hello", ticket: ticket.ticket, clientKey: b64e(clientKey), clientNonce: b64e(clientNonce) },
      async finish(welcome) {
        if (welcome?.type !== "welcome" || welcome.v !== 1) throw new Error(welcome?.error || "handshake refused");
        const serverKey = b64d(welcome.serverKey);
        const serverNonce = b64d(welcome.serverNonce);
        if (serverKey.length !== 65 || serverNonce.length !== 16) throw new Error("bad server key");
        const peer = await subtle().importKey("raw", serverKey, { name: "ECDH", namedCurve: "P-256" }, false, []);
        const shared = new Uint8Array(await subtle().deriveBits({ name: "ECDH", public: peer }, pair.privateKey, 256));
        const transcript = await transcriptHash(ticket.ticket, clientKey, serverKey, clientNonce, serverNonce, welcome.sessionId);
        const keys = await deriveKeys(shared, b64d(ticket.secret), transcript);
        return makeChannel(welcome.sessionId, keys.c2s, keys.s2c);
      },
    };
  }

  /* ---------- interaction events: derived by diffing successive editor contexts ---------- */

  const posKey = (p) => (p ? `${p.line}:${p.column}` : "");
  const selKey = (sels) => (sels || []).map((s) => `${posKey(s.from)}-${posKey(s.to)}:${s.text?.length ?? 0}:${s.text?.slice(0, 64)}`).join("|");

  function diffContexts(prev, next) {
    const events = [];
    if (!next) return events;
    const before = new Set(prev?.openFiles || []);
    const after = new Set(next.openFiles || []);
    for (const path of after) if (!before.has(path)) events.push({ kind: "file_open", path });
    for (const path of before) if (!after.has(path)) events.push({ kind: "file_close", path });
    const pathChanged = (prev?.path || null) !== (next.path || null);
    if (pathChanged && next.path) events.push({ kind: "file_focus", path: next.path, previous: prev?.path || null });
    if (prev && Boolean(prev.focused) !== Boolean(next.focused)) events.push({ kind: next.focused ? "window_focus" : "window_blur", path: next.path || undefined });
    if (prev && Boolean(prev.hidden) !== Boolean(next.hidden)) events.push({ kind: "visibility", hidden: Boolean(next.hidden) });
    if (prev && (prev.view || null) !== (next.view || null)) events.push({ kind: "view", view: next.view });
    if (!next.path) return events;
    const selectionChanged = selKey(prev?.selections) !== selKey(next.selections);
    if (selectionChanged && (next.selections?.length || (!pathChanged && prev?.selections?.length))) {
      events.push({ kind: "selection", path: next.path, cursor: next.cursor, selections: next.selections || [] });
    } else if (!pathChanged && next.cursor && posKey(prev?.cursor) !== posKey(next.cursor)) {
      events.push({ kind: "cursor", path: next.path, cursor: next.cursor });
    }
    const pv = prev?.visible;
    const nv = next.visible;
    if (nv && (pathChanged || !pv || pv.fromLine !== nv.fromLine || pv.toLine !== nv.toLine)) {
      events.push({ kind: "scroll", path: next.path, visible: { fromLine: nv.fromLine, toLine: nv.toLine } });
    }
    return events;
  }

  /* ---------- link lifecycle ---------- */

  const state = {
    started: false, ws: null, channel: null, ready: false, retry: 0, timer: null, heartbeat: null,
    lastContext: null, pendingContext: null, onReady: null, onStatus: null, captureBusy: false,
  };

  function captureMode() {
    try { const m = root.localStorage?.getItem(MODE_KEY); return MODES.includes(m) ? m : "ask"; } catch { return "ask"; }
  }

  function setCaptureMode(mode) {
    if (!MODES.includes(mode)) return;
    try { root.localStorage?.setItem(MODE_KEY, mode); } catch { /* private mode */ }
    send({ type: "capture_mode", mode });
    renderIndicator();
  }

  function setStatus(ready) {
    state.ready = ready;
    renderIndicator();
    try { state.onStatus?.(ready); } catch { /* ignore */ }
  }

  function socketURL() {
    const loc = root.location;
    return `${loc.protocol === "https:" ? "wss:" : "ws:"}//${loc.host}/api/agentlink/ws`;
  }

  function send(message, attachment) {
    const { ws, channel } = state;
    if (!ws || !channel || ws.readyState !== 1) return false;
    channel.seal(message, attachment).then((frame) => {
      if (state.ws === ws && ws.readyState === 1) ws.send(frame);
    }).catch(() => { try { ws.close(); } catch { /* ignore */ } });
    return true;
  }

  async function connect() {
    if (!state.started || state.ws) return;
    let ws = null;
    try {
      const res = await fetch("/api/agentlink/ticket", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: "{}", credentials: "same-origin", cache: "no-store",
      });
      if (!res.ok) throw new Error(`ticket ${res.status}`);
      const ticket = await res.json();
      const hs = await clientHello(ticket);
      if (!state.started) return;
      ws = new WebSocket(socketURL());
      ws.binaryType = "arraybuffer";
      state.ws = ws;
      ws.addEventListener("open", () => ws.send(JSON.stringify(hs.hello)), { once: true });
      let handshake = null;
      ws.addEventListener("message", ({ data }) => {
        if (!state.channel) {
          if (handshake || typeof data !== "string") return;
          let welcome = null;
          try { welcome = JSON.parse(data); } catch { /* invalid */ }
          handshake = hs.finish(welcome).then((channel) => { if (state.ws === ws) state.channel = channel; })
            .catch(() => ws.close());
          return;
        }
        if (typeof data === "string") { ws.close(); return; } // plaintext after the handshake: refuse
        state.channel.open(data).then(({ message }) => onMessage(message)).catch(() => ws.close());
      });
      ws.addEventListener("close", () => {
        if (state.ws !== ws) return;
        state.ws = null;
        state.channel = null;
        clearInterval(state.heartbeat);
        setStatus(false);
        schedule();
      });
      ws.addEventListener("error", () => {});
    } catch {
      if (ws && state.ws === ws) { try { ws.close(); } catch { /* ignore */ } return; }
      schedule();
    }
  }

  function schedule() {
    if (!state.started || state.timer) return;
    const delay = Math.min(30000, 1000 * 2 ** Math.min(state.retry++, 5));
    state.timer = setTimeout(() => { state.timer = null; connect(); }, delay);
  }

  function onMessage(message) {
    if (message.type === "ready") {
      state.retry = 0;
      setStatus(true);
      send({ type: "capture_mode", mode: captureMode() });
      // a fresh link starts from scratch: resend the full context so the server rebuilds state
      state.lastContext = null;
      if (state.pendingContext) sendContext(state.pendingContext);
      clearInterval(state.heartbeat);
      state.heartbeat = setInterval(() => send({ type: "ping", t: Date.now() }), 20000);
      try { state.onReady?.(); } catch { /* ignore */ }
    } else if (message.type === "capture") {
      handleCapture(message);
    } else if (message.type === "revoked") {
      stop();
    }
  }

  function sendContext(context) {
    state.pendingContext = context;
    if (!state.ready) return false;
    const events = diffContexts(state.lastContext, context);
    // events first so an agent following the log sees open/close before the snapshot changes
    if (events.length) send({ type: "events", events });
    send({ type: "context", context });
    state.lastContext = context;
    return true;
  }

  function start({ onReady, onStatus } = {}) {
    state.onReady = onReady || state.onReady;
    state.onStatus = onStatus || state.onStatus;
    if (state.started) return;
    state.started = true;
    renderIndicator();
    connect();
  }

  function stop() {
    state.started = false;
    clearTimeout(state.timer);
    state.timer = null;
    clearInterval(state.heartbeat);
    const ws = state.ws;
    state.ws = null;
    state.channel = null;
    state.lastContext = null;
    state.pendingContext = null;
    if (ws) { try { ws.close(); } catch { /* ignore */ } }
    setStatus(false);
  }

  /* ---------- screen capture: consent, render, shrink to fit, send ---------- */

  let captureLib = null;
  function loadCaptureLib() {
    if (root.QNBCapture) return Promise.resolve(root.QNBCapture);
    if (!captureLib) {
      captureLib = new Promise((resolve, reject) => {
        const s = root.document.createElement("script");
        s.src = "/static/vendor/capture.js";
        s.onload = () => (root.QNBCapture ? resolve(root.QNBCapture) : reject(new Error("capture library missing")));
        s.onerror = () => { captureLib = null; reject(new Error("capture library failed to load")); };
        root.document.head.appendChild(s);
      });
    }
    return captureLib;
  }

  function askConsent(timeoutMs) {
    const doc = root.document;
    return new Promise((resolve) => {
      const box = doc.createElement("div");
      box.className = "agentlink-consent";
      box.dataset.agentlinkUi = "1";
      box.setAttribute("role", "alertdialog");
      box.setAttribute("aria-label", "에이전트 화면 캡처 요청");
      const text = doc.createElement("div");
      text.className = "agentlink-consent-text";
      const count = doc.createElement("span");
      text.append("🔒 MCP 에이전트가 지금 화면 캡처를 요청했습니다. ", count);
      const actions = doc.createElement("div");
      actions.className = "agentlink-consent-actions";
      const finish = (answer) => { clearInterval(tick); box.remove(); resolve(answer); };
      for (const [label, answer] of [["이번만 허용", "once"], ["항상 허용", "always"], ["거부", "deny"]]) {
        const b = doc.createElement("button");
        b.type = "button";
        b.textContent = label;
        b.addEventListener("click", () => finish(answer));
        actions.append(b);
      }
      box.append(text, actions);
      doc.body.append(box);
      const end = Date.now() + timeoutMs;
      const update = () => {
        const left = Math.max(0, Math.ceil((end - Date.now()) / 1000));
        count.textContent = `(${left}초)`;
        if (left <= 0) finish("timeout");
      };
      const tick = setInterval(update, 250);
      update();
      actions.firstChild.focus?.();
    });
  }

  function flash(message) {
    const doc = root.document;
    const toast = doc.createElement("div");
    toast.className = "agentlink-toast";
    toast.dataset.agentlinkUi = "1";
    toast.textContent = message;
    doc.body.append(toast);
    setTimeout(() => toast.remove(), 2600);
  }

  async function handleCapture(req) {
    const reply = (result, attachment) => send({ type: "capture_result", reqId: req.reqId, ...result }, attachment);
    if (state.captureBusy) { reply({ ok: false, error: "이미 다른 캡처를 처리하고 있습니다." }); return; }
    state.captureBusy = true;
    try {
      let mode = captureMode();
      if (mode === "never") { reply({ ok: false, denied: true, error: "사용자가 화면 캡처를 거부하도록 설정했습니다." }); return; }
      if (mode === "ask") {
        const answer = await askConsent(Math.max(3000, Math.min(25000, (req.deadlineMs || 30000) - 3000)));
        if (answer === "always") setCaptureMode("always");
        if (answer === "deny" || answer === "timeout") {
          reply({ ok: false, denied: true, error: answer === "deny" ? "사용자가 화면 캡처를 거부했습니다." : "사용자가 제한 시간 안에 허용하지 않았습니다." });
          return;
        }
      }
      const lib = await loadCaptureLib();
      const shot = await lib.capture({
        format: req.format, maxWidth: req.maxWidth, quality: req.quality,
        maxBytes: 2 * 1024 * 1024 - 96 * 1024,
        filter: (node) => !(node?.dataset && node.dataset.agentlinkUi),
      });
      const bytes = new Uint8Array(await shot.blob.arrayBuffer());
      reply({
        ok: true, mime: shot.blob.type, width: shot.width, height: shot.height,
        devicePixelRatio: root.devicePixelRatio || 1,
        viewport: { width: root.innerWidth, height: root.innerHeight, scrollX: root.scrollX, scrollY: root.scrollY },
      }, bytes);
      flash("📸 에이전트가 화면을 캡처했습니다");
    } catch (err) {
      reply({ ok: false, error: `화면 캡처 실패: ${err?.message || err}` });
    } finally {
      state.captureBusy = false;
    }
  }

  /* ---------- small status pill: link state + capture permission (click to change) ---------- */

  const MODE_LABEL = { ask: "캡처: 물어보기", always: "캡처: 항상 허용", never: "캡처: 거부" };
  function renderIndicator() {
    const doc = root.document;
    if (!doc?.body) return;
    let pill = doc.getElementById("agentlink-indicator");
    if (!state.started) { pill?.remove(); return; }
    if (!pill) {
      pill = doc.createElement("button");
      pill.id = "agentlink-indicator";
      pill.type = "button";
      pill.className = "agentlink-indicator";
      pill.dataset.agentlinkUi = "1"; // never part of a capture
      pill.addEventListener("click", () => setCaptureMode(MODES[(MODES.indexOf(captureMode()) + 1) % MODES.length]));
      doc.body.append(pill);
    }
    pill.dataset.ready = String(state.ready);
    pill.textContent = `${state.ready ? "🔒" : "…"} ${MODE_LABEL[captureMode()]}`;
    pill.title = state.ready
      ? "MCP 에이전트 링크: 종단 암호화(ECDH P-256 + AES-256-GCM)로 연결됨. 눌러서 화면 캡처 허용 방식을 바꿉니다."
      : "MCP 에이전트 링크 연결 중…";
  }

  return {
    PROTOCOL, start, stop, sendContext, setCaptureMode, captureMode,
    isReady: () => state.ready,
    // exported for tests / interop checks
    _internal: { b64e, b64d, transcriptHash, deriveKeys, makeChannel, clientHello, diffContexts, packPlaintext, unpackPlaintext },
  };
});
