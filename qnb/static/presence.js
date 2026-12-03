/* Live presence for the IDE: collaborator colours and shared mouse pointers.
 *
 * Mouse positions go over the collaboration WebSocket ({type: "pointer"}), which the server relays to
 * the workspace's other clients without storing them. A position is a fraction of the window plus,
 * when the mouse is over a file editor, the line/column under it, so it lands on the same code for a
 * viewer whose layout or scroll position differs. Whether to show other people's pointers is a
 * per-browser setting; turning it off also tells the server to stop sending them.
 */
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.QNBPresence = api;
})(typeof self !== "undefined" ? self : this, function () {
  const SETTING_KEY = "qnb:pointers:visible";
  const SEND_INTERVAL = 50; // ms between pointer messages while the mouse moves (≈20 per second)
  const IDLE_FADE = 20000; // a pointer that has not moved for this long is drawn faint
  // Readable with white text, distinct from each other in both themes.
  const PALETTE = ["#1C6ED6", "#D9480F", "#2B8A3E", "#AE3EC9", "#C2255C", "#0B7285", "#5F3DC4", "#A35200"];

  function colorFor(id) {
    const text = String(id ?? "");
    let hash = 2166136261;
    for (let i = 0; i < text.length; i++) hash = Math.imul(hash ^ text.charCodeAt(i), 16777619);
    return PALETTE[(hash >>> 0) % PALETTE.length];
  }

  function readSetting(storage) {
    try {
      return storage?.getItem(SETTING_KEY) !== "0";
    } catch {
      return true;
    }
  }

  /* Wire format of one local pointer position (null when nothing should be sent). */
  function pointerPayload(x, y, width, height, anchor) {
    if (!(width > 0 && height > 0) || !Number.isFinite(x) || !Number.isFinite(y)) return null;
    const clamp = (v) => Math.round(Math.min(1, Math.max(0, v)) * 10000) / 10000;
    const payload = { type: "pointer", vx: clamp(x / width), vy: clamp(y / height) };
    if (anchor && typeof anchor.path === "string" && Number.isInteger(anchor.line) && Number.isInteger(anchor.col)) {
      Object.assign(payload, {
        path: anchor.path, line: anchor.line, col: anchor.col,
        ox: Math.round(anchor.ox * 10) / 10 || 0, oy: Math.round(anchor.oy * 10) / 10 || 0,
      });
    }
    return payload;
  }

  /* Viewport point for a received pointer: on the same code when this browser shows that file. */
  function resolvePoint(msg, width, height, resolveAnchor) {
    if (msg.path && resolveAnchor) {
      const at = resolveAnchor(msg);
      if (at) return at;
    }
    return { x: msg.vx * width, y: msg.vy * height };
  }

  let hooks = null;
  let layer = null;
  let visible = true;
  let lastMove = null;
  let sendTimer = null;
  let lastSentAt = 0;
  let shownRemotely = false;
  let placeFrame = 0;
  const pointers = new Map(); // sessionId -> { el, label, msg, movedAt }

  function ensureLayer() {
    if (layer?.isConnected) return layer;
    layer = document.createElement("div");
    layer.className = "remote-pointers";
    layer.setAttribute("aria-hidden", "true");
    document.body.append(layer);
    return layer;
  }

  function pointerNode(msg) {
    const el = document.createElement("div");
    el.className = "remote-pointer";
    el.innerHTML = '<svg viewBox="0 0 16 20" width="16" height="20"><path d="M1.5 1.5v15.2l4.1-3.9 2.6 5.9 2.7-1.2-2.6-5.8 5.7-.3Z"/></svg>';
    const label = document.createElement("span");
    label.className = "remote-pointer-label";
    el.append(label);
    ensureLayer().append(el);
    return { el, label, msg, movedAt: 0 };
  }

  function place(entry) {
    const { x, y } = resolvePoint(entry.msg, window.innerWidth, window.innerHeight, hooks?.resolveAnchor);
    entry.el.style.transform = `translate(${Math.round(x)}px, ${Math.round(y)}px)`;
    entry.el.classList.toggle("idle", Date.now() - entry.movedAt > IDLE_FADE);
  }

  function placeAll() {
    placeFrame = 0;
    for (const entry of pointers.values()) place(entry);
  }

  function schedulePlaceAll() {
    if (!placeFrame && pointers.size) placeFrame = requestAnimationFrame(placeAll);
  }

  function remove(sessionId) {
    const entry = pointers.get(sessionId);
    if (!entry) return;
    entry.el.remove();
    pointers.delete(sessionId);
  }

  function clear() {
    for (const id of [...pointers.keys()]) remove(id);
  }

  /* A {type: "pointer"} event from the server. */
  function receive(msg) {
    if (!visible || !msg || typeof msg.sessionId !== "string") return;
    if (hooks?.selfSession?.() === msg.sessionId) return;
    if (msg.hidden) {
      remove(msg.sessionId);
      return;
    }
    if (!Number.isFinite(msg.vx) || !Number.isFinite(msg.vy)) return;
    let entry = pointers.get(msg.sessionId);
    if (!entry) entry = pointerNode(msg);
    pointers.set(msg.sessionId, entry);
    entry.msg = msg;
    entry.movedAt = Date.now();
    const name = msg.nickname || msg.handle || "사용자";
    if (entry.label.textContent !== name) entry.label.textContent = name;
    entry.el.title = msg.handle || name;
    entry.el.style.setProperty("--rp-color", colorFor(msg.accountId ?? msg.sessionId));
    place(entry);
  }

  /* Drop pointers of sessions that left the workspace. */
  function prune(sessionIds) {
    const present = new Set(sessionIds);
    for (const id of [...pointers.keys()]) if (!present.has(id)) remove(id);
  }

  function send(payload) {
    if (!hooks?.hasPeers?.()) return false;
    return hooks.send(payload);
  }

  function flush() {
    sendTimer = null;
    if (!lastMove) return;
    const { x, y, target } = lastMove;
    lastMove = null;
    const payload = pointerPayload(x, y, window.innerWidth, window.innerHeight, hooks?.anchorAt?.(x, y, target));
    if (payload && send(payload)) {
      lastSentAt = Date.now();
      shownRemotely = true;
    }
  }

  function onMove(event) {
    if (event.pointerType === "touch") return;
    lastMove = { x: event.clientX, y: event.clientY, target: event.target };
    if (sendTimer) return;
    sendTimer = setTimeout(flush, Math.max(0, SEND_INTERVAL - (Date.now() - lastSentAt)));
  }

  function hideLocal() {
    clearTimeout(sendTimer);
    sendTimer = null;
    lastMove = null;
    if (shownRemotely && send({ type: "pointer", hidden: true })) shownRemotely = false;
  }

  function setVisible(next, { persist = true } = {}) {
    visible = Boolean(next);
    if (persist) {
      try {
        window.localStorage.setItem(SETTING_KEY, visible ? "1" : "0");
      } catch {
        // private mode: the choice lasts for this page only
      }
    }
    if (!visible) clear();
    hooks?.send({ type: "pointer_subscribe", enabled: visible });
    document.dispatchEvent(new CustomEvent("qnb:pointers-visibility", { detail: { visible } }));
  }

  /* hooks: send(obj) → bool, hasPeers() → bool, selfSession() → id, anchorAt(x, y, target) → {path,
   * line, col, ox, oy} | null, resolveAnchor(msg) → {x, y} | null. */
  function attach(options) {
    hooks = options;
    visible = readSetting(window.localStorage);
    document.addEventListener("pointermove", onMove, { passive: true });
    document.documentElement.addEventListener("mouseleave", hideLocal);
    document.addEventListener("visibilitychange", () => { if (document.hidden) hideLocal(); });
    window.addEventListener("blur", hideLocal);
    window.addEventListener("resize", schedulePlaceAll);
    document.addEventListener("scroll", schedulePlaceAll, { capture: true, passive: true });
    setInterval(() => { for (const entry of pointers.values()) entry.el.classList.toggle("idle", Date.now() - entry.movedAt > IDLE_FADE); }, 5000);
    const toggle = document.getElementById("pref-remote-pointers");
    if (toggle) {
      toggle.checked = visible;
      toggle.addEventListener("change", () => setVisible(toggle.checked));
    }
  }

  /* Called whenever the collaboration socket (re)opens: the server forgets the choice on disconnect. */
  function connected() {
    shownRemotely = false;
    if (!visible) hooks?.send({ type: "pointer_subscribe", enabled: false });
  }

  function disconnected() {
    clear();
    shownRemotely = false;
  }

  return {
    attach, connected, disconnected, receive, prune, clear, colorFor, setVisible, refresh: schedulePlaceAll,
    isVisible: () => visible,
    // exposed for tests
    pointerPayload, resolvePoint, readSetting, SETTING_KEY, PALETTE,
  };
});
