/* ⛓ 오케스트레이션 pane: draw and edit the node graph of a .orch file.
 *
 * The server parses the file (/api/orchestration/parse) and applies edits (/api/orchestration/edit);
 * this view draws the selected flow as boxes and connections and turns mouse actions into edit
 * operations — add a node, drag from an output to another node to connect, drag a node to move it,
 * click to change its instruction — then writes the returned text back into the open editor. Flows are
 * published as MCP tools (orch_<orchestration>_<flow>) for the CLI agent that carries them out. */
window.QNBOrch = (() => {
  const NS = "http://www.w3.org/2000/svg";
  const W = 172;
  const KIND_LABEL = {
    prompt: "프롬프트 ★", route: "라우트 ★", mux: "멀티플렉서 ★", database: "데이터베이스 ★", web: "웹 ★",
    function: "함수 (Python)", tool: "MCP 도구", input: "입력", output: "출력",
  };
  const GLYPH = { prompt: "✎", route: "⎇", mux: "⋈", database: "⛁", web: "🌐", function: "ƒ", tool: "⚙", input: "⇥", output: "⇤" };
  const COLOR = {
    prompt: "#d97706", route: "#d97706", mux: "#d97706", database: "#d97706", web: "#d97706",
    function: "#4338ca", tool: "#4338ca", input: "#059669", output: "#0e7490",
  };
  const MEDIA = ["text", "image", "audio", "pdf", "csv", "file", "json"];
  const FORMATS = ["markdown", "text", "json", "image", "audio", "pdf", "csv", "file"];
  const STARTER = [
    "# 에이전트 오케스트레이션: 노드를 선언하고 flow 아래에 연결(a -> b)을 적습니다.",
    "# ★ prompt · route · mux · database · web 노드는 CLI 에이전트가 수행하고, 나머지는 서버가 합니다.",
    "orchestration Main",
    "  input question : text",
    '  prompt answer = "질문에 근거를 들어 답한다"',
    "  output show : markdown",
    "",
    "  flow ask",
    "    question -> answer -> show",
    "",
  ].join("\n");

  let host = null;
  let els = null;
  const st = {
    path: null, text: "", data: [], errors: [], tools: [], orch: null, flow: null, pendingFlow: null,
    sel: null, view: { x: 30, y: 30, k: 1 }, drag: null, seq: 0, moved: {}, busy: false, note: "",
  };
  let registerTimer = null;

  const $ = (id) => document.getElementById(id);
  const svgEl = (tag, attrs = {}, parent) => {
    const e = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
    if (parent) parent.append(e);
    return e;
  };
  const el = (tag, text, cls) => {
    const e = document.createElement(tag);
    if (text !== undefined && text !== null) e.textContent = text;
    if (cls) e.className = cls;
    return e;
  };
  const clip = (s, n) => (s && s.length > n ? s.slice(0, n - 1) + "…" : s || "");
  /** Clip to a width in half-width cells (Hangul and other wide characters take two). */
  const clipW = (s, cells) => {
    let w = 0;
    let out = "";
    for (const ch of s || "") {
      const cw = /[\u1100-\u11ff\u2e80-\ua4cf\uac00-\ud7a3\uf900-\ufaff\uff00-\uffef]/.test(ch) ? 2 : 1;
      if (w + cw > cells - 1) return out + "…";
      out += ch;
      w += cw;
    }
    return out;
  };

  // ------------------------------------------------------------------ data access
  const current = () => st.data.find((o) => o.name === st.orch) || st.data[0] || null;
  const flowOf = (o) => (o && st.flow ? o.flows.find((f) => f.name === st.flow) : null);
  const nodeOf = (o, name) => o?.nodes.find((n) => n.name === name);
  const height = (n) => Math.max(54, (n.ports?.length || 0) * 22 + 16);

  // ------------------------------------------------------------------ mount / show
  function mount(callbacks) {
    host = callbacks;
    const root = $("viz-orch-content");
    if (!root) return;
    root.replaceChildren();
    const bar = el("div", undefined, "orch-bar");
    const errors = el("div", undefined, "orch-errors");
    const main = el("div", undefined, "orch-main");
    const svg = svgEl("svg", { class: "orch-svg", tabindex: "0", "aria-label": "오케스트레이션 그래프" });
    const side = el("aside", undefined, "orch-side");
    main.append(svg, side);
    root.append(bar, errors, main);
    els = { root, bar, errors, svg, side };
    svg.addEventListener("pointerdown", onPointerDown);
    svg.addEventListener("pointermove", onPointerMove);
    svg.addEventListener("pointerup", onPointerUp);
    svg.addEventListener("wheel", onWheel, { passive: false });
    svg.addEventListener("keydown", onKey);
    $("viz-orch-new")?.addEventListener("click", () => createFile());
  }

  async function show(text, context = {}, { register = false } = {}) {
    if (!els) return null;
    if (context.path && context.path !== st.path) {
      st.path = context.path;
      st.orch = null;
      st.flow = null;
      st.sel = null;
      st.pendingFlow = null;
      st.view = { x: 30, y: 30, k: 1 };
      st.needFit = true;
    }
    st.text = text;
    $("viz-orch-empty").hidden = true;
    els.root.hidden = false;
    const res = await parse(register);
    if (!register) {
      clearTimeout(registerTimer);
      registerTimer = setTimeout(() => parse(true), 1500);   // publish the flows as MCP tools once typing settles
    }
    return res;
  }

  async function parse(register) {
    const seq = ++st.seq;
    let res;
    try {
      res = await host.api("orchestration/parse", { source: st.text, path: st.path, register });
    } catch (err) {
      st.errors = [{ error: err.message }];
      render();
      return null;
    }
    if (seq !== st.seq && !register) return res;
    const keep = new Map(st.data.map((o) => [o.name, o]));
    // a block with an error keeps its last good drawing (marked stale) until it is fixed
    st.data = res.orchestrations;
    for (const e of res.errors) {
      if (e.orchestration && keep.has(e.orchestration) && !st.data.some((o) => o.name === e.orchestration)) {
        st.data.push({ ...keep.get(e.orchestration), stale: true });
      }
    }
    st.errors = res.errors;
    if (res.tools) st.tools = res.tools;
    if (!st.data.some((o) => o.name === st.orch)) st.orch = st.data[0]?.name || null;
    const o = current();
    if (o && !o.flows.some((f) => f.name === st.flow) && (!st.pendingFlow || st.flow !== st.pendingFlow)) {
      st.flow = o.flows[0]?.name || null;
    }
    if (o && st.pendingFlow && o.flows.some((f) => f.name === st.pendingFlow)) st.pendingFlow = null;
    render();
    return res;
  }

  function redraw() { if (els && st.path) render(); }

  function highlightLine(path, line) {
    if (path !== st.path) return;
    const o = current();
    if (!o) return;
    const node = o.nodes.find((n) => n.line === line);
    const flow = o.flows.find((f) => f.line === line);
    if (node) st.sel = { type: "node", name: node.name };
    else if (flow) { st.flow = flow.name; st.sel = null; }
    else return;
    render();
  }

  async function createFile() {
    if (!host) return;
    const name = prompt("새 오케스트레이션 파일 이름", "/orchestrations/main.orch");
    if (!name) return;
    const path = (name.startsWith("/") ? name : "/" + name).replace(/(\.orch)?$/, ".orch");
    await host.runTask(async () => {
      await host.ensureDir(path.slice(0, path.lastIndexOf("/")) || "/");
      await host.writeOrUpdateFile(path, STARTER);
      await host.refreshExplorer();
      await host.openFile(path);
    });
  }

  // ------------------------------------------------------------------ edits
  async function edit(operations, select) {
    const o = current();
    const source = host.fileText?.(st.path) ?? st.text;
    if (st.busy) return false;
    st.busy = true;
    try {
      const res = await host.api("orchestration/edit", {
        source, orchestration: o?.name || st.orch || "Main", operations, path: st.path,
      });
      host.replaceFileText(st.path, res.source);
      st.text = res.source;
      st.note = res.changes.join(" · ");
      st.moved = {};
      if (select !== undefined) st.sel = select;
      await parse(false);
      return true;
    } catch (err) {
      st.note = "";
      flash(err.message);
      render();
      return false;
    } finally {
      st.busy = false;
    }
  }

  function flash(message) {
    st.flash = message;
    clearTimeout(flash.t);
    flash.t = setTimeout(() => { st.flash = null; renderBar(); }, 6000);
    renderBar();
  }

  function freshName(o, base) {
    const used = new Set([...(o?.nodes || []).map((n) => n.name), ...(o?.flows || []).map((f) => f.name),
      ...(o?.groups || []).map((g) => g.name), ...(o?.caches || []).map((c) => c.name)]);
    let i = 1;
    while (used.has(`${base}${i}`)) i++;
    return `${base}${i}`;
  }

  function addNode(kind) {
    const o = current();
    const name = freshName(o, { prompt: "step", route: "pick", mux: "merge", database: "db", web: "search",
      function: "fn", tool: "call", input: "in", output: "out" }[kind] || "node");
    const r = els.svg.getBoundingClientRect();
    const v = st.view;
    const position = [(r.width / 2 - v.x) / v.k - W / 2, (r.height / 2 - v.y) / v.k - 27];
    const op = { op: "add_node", kind, name, position };
    if (["prompt", "database", "web"].includes(kind)) op.prompt = "무엇을 할지 적으세요";
    if (kind === "route" || kind === "mux") { op.prompt = "어느 쪽인지 고른다"; op.ports = ["yes", "no"]; }
    if (kind === "function") op.python = "agents/main.py:run";
    if (kind === "tool") op.tool = "qnb_list_files(path = input)";
    if (kind === "input") op.media = "text";
    // keep the positions the user sees so adding a node does not shuffle the others
    edit([{ op: "set_layout", positions: livePositions(o) }, op], { type: "node", name });
  }

  // ------------------------------------------------------------------ layout
  function layout(o, flow) {
    const pos = {};
    const saved = o.layout || {};
    for (const n of o.nodes) if (saved[n.name]) pos[n.name] = [...saved[n.name]];
    const perStage = {};
    let bottom = 0;
    for (const s of flow?.plan || []) {
      if (pos[s.node]) continue;
      const i = perStage[s.stage] = (perStage[s.stage] || 0) + 1;
      pos[s.node] = [40 + (s.stage - 1) * 230, 40 + (i - 1) * 100];
    }
    for (const p of Object.values(pos)) bottom = Math.max(bottom, p[1]);
    let x = 40;
    for (const n of o.nodes) {
      if (pos[n.name]) continue;
      pos[n.name] = [x, bottom + 130];
      x += W + 30;
    }
    for (const [n, p] of Object.entries(st.moved)) pos[n] = p;
    return pos;
  }

  function livePositions(o) {
    const pos = layout(o, flowOf(o));
    const out = {};
    for (const [n, p] of Object.entries(pos)) out[n] = [Math.round(p[0]), Math.round(p[1])];
    return out;
  }

  // ------------------------------------------------------------------ rendering
  function render() {
    if (!els) return;
    renderBar();
    renderErrors();
    renderGraph();
    renderSide();
    if (st.needFit && current() && els.svg.getBoundingClientRect().width > 0) {
      st.needFit = false;
      fitView();
    }
  }

  function renderBar() {
    const o = current();
    const bar = els.bar;
    bar.replaceChildren();
    bar.append(el("strong", st.path ? st.path.split("/").pop() : "", "orch-file"));
    if (st.data.length > 1) {
      const sel = el("select");
      for (const x of st.data) sel.append(new Option(x.name, x.name, false, x.name === o?.name));
      sel.onchange = () => { st.orch = sel.value; st.flow = null; st.sel = null; parse(false); };
      bar.append(sel);
    } else if (o) {
      bar.append(el("span", o.name + (o.stale ? " (오류 — 마지막 정상 상태)" : ""), "orch-name"));
    }
    const tabs = el("div", undefined, "orch-tabs");
    const flows = [...(o?.flows || []).map((f) => f.name)];
    if (st.pendingFlow && !flows.includes(st.pendingFlow)) flows.push(st.pendingFlow);
    for (const name of flows) {
      const b = el("button", name, "orch-tab" + (name === st.flow ? " active" : ""));
      b.type = "button";
      b.onclick = () => { st.flow = name; st.sel = null; render(); };
      tabs.append(b);
    }
    const addFlow = el("button", "＋ 플로", "orch-tab add");
    addFlow.type = "button";
    addFlow.title = "새 플로: 이름을 정한 뒤 노드의 출구에서 다른 노드로 끌어 연결하세요";
    addFlow.onclick = () => {
      const name = prompt("새 플로 이름", freshName(o, "flow"));
      if (!name) return;
      st.pendingFlow = name.trim();
      st.flow = st.pendingFlow;
      st.sel = null;
      render();
    };
    tabs.append(addFlow);
    bar.append(tabs);
    const kind = el("select", undefined, "orch-add");
    kind.append(new Option("＋ 노드", ""));
    for (const k of Object.keys(KIND_LABEL)) kind.append(new Option(`${GLYPH[k]} ${KIND_LABEL[k]}`, k));
    kind.onchange = () => { const k = kind.value; kind.value = ""; if (k) addNode(k); };
    kind.disabled = !o && st.data.length > 0;
    bar.append(kind);
    const fit = el("button", "⤢", "orch-icon");
    fit.type = "button";
    fit.title = "그래프 전체 보기";
    fit.onclick = () => fitView();
    bar.append(fit);
    const tool = st.tools.find((t) => t.orchestration === o?.name && t.flow === st.flow && !t.function);
    if (tool) {
      const tag = el("code", `MCP ${tool.tool}`, "orch-tool");
      tag.title = "CLI 에이전트가 이 이름의 MCP 도구로 플로를 실행합니다 (mode=\"plan\"이면 계획만).";
      bar.append(tag);
    }
    if (st.flash) bar.append(el("span", st.flash, "orch-flash error"));
    else if (st.note) bar.append(el("span", st.note, "orch-flash"));
  }

  function renderErrors() {
    els.errors.replaceChildren();
    for (const e of st.errors) {
      const row = el("button", `${e.line ? e.line + "행: " : ""}${e.error}`, "orch-error");
      row.type = "button";
      row.onclick = () => e.line && host.openAndJump(st.path, e.line);
      els.errors.append(row);
    }
    if (!st.data.length && !st.errors.length) {
      const b = el("button", "＋ 오케스트레이션 블록 추가", "orch-error add");
      b.type = "button";
      b.onclick = () => {
        st.orch = "Main";
        edit([{ op: "add_node", kind: "input", name: "question", media: "text" }]);
      };
      els.errors.append(b);
    }
  }

  function renderGraph() {
    const svg = els.svg;
    svg.replaceChildren();
    const o = current();
    if (!o) return;
    const flow = flowOf(o);
    const inFlow = new Set(flow ? flow.nodes : []);
    const pos = layout(o, flow);
    const v = st.view;
    const defs = svgEl("defs", {}, svg);
    const marker = svgEl("marker", { id: "orch-arrow", viewBox: "0 0 10 10", refX: "9", refY: "5", markerWidth: "7", markerHeight: "7", orient: "auto-start-reverse" }, defs);
    svgEl("path", { d: "M 0 0 L 10 5 L 0 10 z", class: "orch-arrowhead" }, marker);
    const g = svgEl("g", { transform: `translate(${v.x} ${v.y}) scale(${v.k})` }, svg);
    st.pos = pos;

    // groups behind everything
    for (const grp of o.groups) {
      const members = grp.members.filter((m) => pos[m]);
      if (!members.length) continue;
      const xs = members.map((m) => pos[m][0]);
      const ys = members.map((m) => pos[m][1]);
      const x0 = Math.min(...xs) - 14;
      const y0 = Math.min(...ys) - 30;
      const x1 = Math.max(...members.map((m) => pos[m][0] + W)) + 14;
      const y1 = Math.max(...members.map((m) => pos[m][1] + height(nodeOf(o, m)))) + 14;
      const sel = st.sel?.type === "group" && st.sel.name === grp.name;
      const box = svgEl("g", { class: "orch-group" + (grp.preprompt ? " pre" : "") + (sel ? " selected" : ""), "data-group": grp.name }, g);
      svgEl("rect", { x: x0, y: y0, width: x1 - x0, height: y1 - y0, rx: 12 }, box);
      const label = svgEl("text", { x: x0 + 10, y: y0 + 17 }, box);
      label.textContent = `▣ ${grp.name}` + (grp.preprompt ? ` · ${clip(grp.preprompt, 34)}` : " · 시각화 그룹");
    }

    // connections of the current flow
    const outPort = (n, port) => {
      const node = nodeOf(o, n);
      const p = pos[n];
      if (!node.ports?.length || !port) return [p[0] + W, p[1] + height(node) / 2];
      const i = node.ports.indexOf(port);
      return [p[0] + W, p[1] + (height(node) * (i + 1)) / (node.ports.length + 1)];
    };
    const inPort = (n) => [pos[n][0], pos[n][1] + height(nodeOf(o, n)) / 2];
    for (const e of flow?.edges || []) {
      if (!pos[e.from] || !pos[e.to]) continue;
      const [x1, y1] = outPort(e.from, e.port);
      const [x2, y2] = inPort(e.to);
      const dx = Math.max(40, Math.abs(x2 - x1) / 2);
      const d = `M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`;
      const sel = st.sel?.type === "edge" && st.sel.from === e.from && st.sel.to === e.to && (st.sel.port || null) === (e.port || null);
      const eg = svgEl("g", { class: "orch-edge" + (sel ? " selected" : "") + (e.port ? " branch" : ""),
        "data-edge": JSON.stringify([e.from, e.port || null, e.to]) }, g);
      svgEl("path", { d, class: "hit" }, eg);
      svgEl("path", { d, class: "line", "marker-end": "url(#orch-arrow)" }, eg);
    }

    // nodes
    for (const n of o.nodes) {
      const [x, y] = pos[n.name];
      const h = height(n);
      const sel = st.sel?.type === "node" && st.sel.name === n.name;
      const ng = svgEl("g", {
        class: `orch-node kind-${n.kind}` + (sel ? " selected" : "") + (flow && !inFlow.has(n.name) ? " outside" : "") + (n.byAgent ? " agent" : ""),
        transform: `translate(${x} ${y})`, "data-node": n.name,
      }, g);
      svgEl("rect", { width: W, height: h, rx: 10, style: `--kind:${COLOR[n.kind]}` }, ng);
      svgEl("rect", { width: 5, height: h, rx: 2, class: "stripe", style: `fill:${COLOR[n.kind]}` }, ng);
      const title = svgEl("text", { x: 14, y: 21, class: "title" }, ng);
      title.textContent = `${GLYPH[n.kind]} ${clip(n.name, 16)}`;
      if (n.byAgent) {
        const star = svgEl("text", { x: W - 14, y: 18, class: "star" }, ng);
        star.textContent = "★";
      }
      const sub = svgEl("text", { x: 14, y: 39, class: "sub" }, ng);
      sub.textContent = clipW(n.kind === "input" || n.kind === "output" ? `${n.kind} · ${n.executor}` : n.prompt || n.executor, 22);
      if (n.kind !== "input") svgEl("circle", { cx: 0, cy: h / 2, r: 5, class: "port in" }, ng);
      const ports = n.ports?.length ? n.ports : [null];
      ports.forEach((p, i) => {
        const cy = p ? (h * (i + 1)) / (ports.length + 1) : h / 2;
        const c = svgEl("circle", { cx: W, cy, r: 6, class: "port out", "data-port": p || "" }, ng);
        c.dataset.node = n.name;
        if (p) {
          const t = svgEl("text", { x: W + 9, y: cy - 6, class: "port-label" }, ng);
          t.textContent = p;
        }
      });
    }
    if (st.drag?.type === "link" && st.drag.to) {
      const [x1, y1] = outPort(st.drag.from, st.drag.port);
      const [x2, y2] = st.drag.to;
      svgEl("path", { d: `M ${x1} ${y1} L ${x2} ${y2}`, class: "orch-link-temp" }, g);
    }
    if (flow && !flow.edges.length || (!flow && st.pendingFlow)) {
      const hint = svgEl("text", { x: 20, y: -8, class: "orch-hint" }, g);
      hint.textContent = "노드 오른쪽 출구(●)에서 다른 노드로 끌어 연결하면 플로가 만들어집니다.";
    }
  }

  function fitView() {
    const o = current();
    if (!o || !st.pos) return;
    const names = Object.keys(st.pos);
    if (!names.length) return;
    const x0 = Math.min(...names.map((n) => st.pos[n][0])) - 30;
    const y0 = Math.min(...names.map((n) => st.pos[n][1])) - 40;
    const x1 = Math.max(...names.map((n) => st.pos[n][0] + W)) + 30;
    const y1 = Math.max(...names.map((n) => st.pos[n][1] + 80)) + 20;
    const r = els.svg.getBoundingClientRect();
    const k = Math.max(0.3, Math.min(1.2, r.width / (x1 - x0), r.height / (y1 - y0)));
    st.view = { k, x: (r.width - (x1 - x0) * k) / 2 - x0 * k, y: (r.height - (y1 - y0) * k) / 2 - y0 * k };
    renderGraph();
  }

  // ------------------------------------------------------------------ side panel
  function field(label, input) {
    const wrap = el("label", undefined, "orch-field");
    wrap.append(el("span", label), input);
    return wrap;
  }
  function textInput(value, placeholder = "") {
    const i = el("input");
    i.type = "text";
    i.value = value ?? "";
    i.placeholder = placeholder;
    i.spellcheck = false;
    return i;
  }
  function select(options, value) {
    const s = el("select");
    for (const [v, label] of options) s.append(new Option(label, v, false, v === value));
    return s;
  }
  function button(text, onclick, cls = "") {
    const b = el("button", text, cls);
    b.type = "button";
    b.onclick = onclick;
    return b;
  }

  function renderSide() {
    const side = els.side;
    side.replaceChildren();
    const o = current();
    if (!o) {
      side.append(el("p", ".orch 파일에 orchestration 블록이 없습니다.", "orch-muted"));
      return;
    }
    if (st.sel?.type === "node" && nodeOf(o, st.sel.name)) return renderNodeForm(o, nodeOf(o, st.sel.name));
    if (st.sel?.type === "edge") return renderEdgePanel(o);
    if (st.sel?.type === "group" && o.groups.some((g) => g.name === st.sel.name)) {
      return renderGroupForm(o, o.groups.find((g) => g.name === st.sel.name));
    }
    renderFlowPanel(o);
  }

  function renderNodeForm(o, n) {
    const side = els.side;
    side.append(el("h4", `${GLYPH[n.kind]} 노드 ${n.name}`));
    const name = textInput(n.name);
    const kind = select(Object.keys(KIND_LABEL).map((k) => [k, `${GLYPH[k]} ${KIND_LABEL[k]}`]), n.kind);
    side.append(field("이름", name), field("종류", kind));
    const box = el("div", undefined, "orch-kind-fields");
    side.append(box);
    const inputs = {};
    const fill = () => {
      box.replaceChildren();
      const k = kind.value;
      if (["prompt", "route", "mux", "database", "web"].includes(k)) {
        inputs.prompt = el("textarea");
        inputs.prompt.rows = 5;
        inputs.prompt.value = n.prompt ?? "";
        box.append(field(k === "route" ? "지시 (함수로 고르면 비워도 됨)" : "지시 — CLI 에이전트가 수행", inputs.prompt));
      }
      if (k === "route" || k === "mux") {
        inputs.ports = textInput((n.ports || ["yes", "no"]).join(", "), "bug, idea");
        box.append(field("출구 (쉼표로 구분, 둘 이상)", inputs.ports));
      }
      if (k === "route") {
        inputs.python = textInput(n.kind === "route" ? n.python || "" : "", "파일.py:함수 (비우면 에이전트가 고름)");
        box.append(field("함수로 고르기 (선택)", inputs.python));
      }
      if (k === "function") {
        inputs.python = textInput(n.python || "", "agents/main.py:run");
        box.append(field("Python 함수 (파일.py:함수)", inputs.python));
      }
      if (k === "tool") {
        inputs.tool = textInput(n.tool || "", "qnb_list_files(path = input)");
        box.append(field("MCP 도구 호출", inputs.tool));
      }
      if (k === "input") {
        inputs.media = select(MEDIA.map((m) => [m, m]), n.media || "text");
        inputs.file = textInput(n.default?.file || "", "/docs/a.pdf (선택)");
        inputs.value = textInput(n.default && "value" in n.default ? JSON.stringify(n.default.value) : "", "JSON 기본값 (선택)");
        box.append(field("종류", inputs.media), field("기본 파일", inputs.file), field("기본값", inputs.value));
      }
      if (k === "output") {
        inputs.format = select(FORMATS.map((f) => [f, f]), n.format || "markdown");
        box.append(field("사용자에게 보일 형식", inputs.format));
      }
    };
    kind.onchange = fill;
    fill();
    let groupsBox = null;
    if (o.groups.length) {
      groupsBox = el("div", undefined, "orch-checks");
      groupsBox.append(el("span", "그룹 (프리 프롬프트)"));
      for (const g of o.groups) {
        const lab = el("label");
        const c = el("input");
        c.type = "checkbox";
        c.checked = g.members.includes(n.name);
        c.dataset.group = g.name;
        lab.append(c, ` ${g.name}`);
        groupsBox.append(lab);
      }
      side.append(groupsBox);
    }
    const save = button("저장", () => {
      const op = { op: "update_node", name: n.name, kind: kind.value };
      if (name.value.trim() !== n.name) op.new_name = name.value.trim();
      if (inputs.prompt) op.prompt = inputs.prompt.value;
      if (inputs.ports) op.ports = inputs.ports.value.split(",").map((s) => s.trim()).filter(Boolean);
      if (inputs.python) op.python = inputs.python.value.trim();
      if (inputs.tool) op.tool = inputs.tool.value.trim();
      if (inputs.media) op.media = inputs.media.value;
      if (inputs.file) op.file = inputs.file.value.trim();
      if (inputs.value) {
        const raw = inputs.value.value.trim();
        if (raw) {
          try { op.value = JSON.parse(raw); } catch { op.value = raw; }
        } else op.value = null;
      }
      if (inputs.format) op.format = inputs.format.value;
      const finalName = op.new_name || n.name;
      const ops = [op];
      for (const c of groupsBox ? groupsBox.querySelectorAll("input") : []) {
        const g = o.groups.find((x) => x.name === c.dataset.group);
        const has = g.members.includes(n.name);
        if (c.checked !== has) {
          const members = g.members.map((m) => (m === n.name ? finalName : m)).filter((m) => c.checked || m !== finalName);
          if (c.checked) members.push(finalName);
          ops.push({ op: "update_group", name: g.name, members });
        }
      }
      edit(ops, { type: "node", name: finalName });
    }, "primary");
    const del = button("삭제", () => {
      if (confirm(`노드 ${n.name}과(와) 그 연결을 지울까요?`)) edit([{ op: "remove_node", name: n.name }], null);
    }, "danger");
    const code = button("코드 보기", () => host.openAndJump(st.path, n.line));
    const actions = el("div", undefined, "orch-actions");
    actions.append(save, del, code);
    side.append(actions);
    const fn = st.tools.find((t) => t.function && t.orchestration === o.name && t.flow === n.name);
    if (fn) side.append(el("p", `내장 MCP 도구 ${fn.tool}로도 부를 수 있습니다.`, "orch-muted"));
  }

  function renderEdgePanel(o) {
    const s = st.sel;
    els.side.append(el("h4", "연결"), el("p", `${s.from}${s.port ? "." + s.port : ""} → ${s.to}`, "orch-mono"),
      el("p", s.port ? `${s.from}가 출구 ${s.port}를 고를 때만 이어집니다.` : "앞 노드의 결과가 그대로 넘어갑니다. 여러 연결이 들어오는 노드는 모두 도착한 뒤 {보낸 노드: 값}을 받습니다.", "orch-muted"));
    const actions = el("div", undefined, "orch-actions");
    actions.append(button("연결 삭제", () => edit([{ op: "remove_edge", flow: st.flow, from: s.from, port: s.port || undefined, to: s.to }], null), "danger"));
    els.side.append(actions);
  }

  function renderGroupForm(o, g) {
    const side = els.side;
    side.append(el("h4", `▣ 그룹 ${g.name}`));
    const name = textInput(g.name);
    const pre = el("textarea");
    pre.rows = 4;
    pre.value = g.preprompt;
    side.append(field("이름", name), field("프리 프롬프트 (비우면 시각화용 묶음)", pre));
    const checks = el("div", undefined, "orch-checks");
    checks.append(el("span", "구성 노드"));
    for (const n of o.nodes) {
      const lab = el("label");
      const c = el("input");
      c.type = "checkbox";
      c.checked = g.members.includes(n.name);
      c.value = n.name;
      lab.append(c, ` ${GLYPH[n.kind]} ${n.name}`);
      checks.append(lab);
    }
    side.append(checks);
    const actions = el("div", undefined, "orch-actions");
    actions.append(
      button("저장", () => {
        const op = { op: "update_group", name: g.name, preprompt: pre.value,
          members: [...checks.querySelectorAll("input:checked")].map((c) => c.value) };
        if (name.value.trim() && name.value.trim() !== g.name) op.new_name = name.value.trim();
        edit([op], { type: "group", name: op.new_name || g.name });
      }, "primary"),
      button("삭제", () => edit([{ op: "remove_group", name: g.name }], null), "danger"),
      button("코드 보기", () => host.openAndJump(st.path, g.line)),
    );
    side.append(actions);
  }

  function renderFlowPanel(o) {
    const side = els.side;
    const flow = flowOf(o);
    if (flow) {
      side.append(el("h4", `플로 ${flow.name}`));
      const tool = st.tools.find((t) => t.orchestration === o.name && t.flow === flow.name && !t.function);
      side.append(el("p", tool ? `CLI 에이전트가 MCP 도구 ${tool.tool}로 실행합니다. ★ 단계는 에이전트가 직접 수행합니다.`
        : "저장된 뒤 MCP 도구로 등록됩니다.", "orch-muted"));
      const list = el("ol", undefined, "orch-plan");
      for (const s of flow.plan) {
        const li = el("li");
        li.append(el("span", `${s.stage}`, "stage"), el("span", `${s.performer === "agent" ? "★ " : ""}${GLYPH[s.kind]} ${s.node}`, "who"));
        if (s.outputs) li.append(el("small", Object.entries(s.outputs).map(([p, t]) => `${p} → ${t.join(", ") || "끝"}`).join(" · ")));
        li.onclick = () => { st.sel = { type: "node", name: s.node }; render(); };
        list.append(li);
      }
      side.append(list);
      const actions = el("div", undefined, "orch-actions");
      actions.append(
        button("이름 바꾸기", () => {
          const nn = prompt("플로 이름", flow.name);
          if (nn && nn.trim() !== flow.name) { st.flow = nn.trim(); edit([{ op: "rename", name: flow.name, new_name: nn.trim() }]); }
        }),
        button("플로 삭제", () => { if (confirm(`플로 ${flow.name}을 지울까요? (노드는 남습니다)`)) { st.flow = null; edit([{ op: "remove_flow", name: flow.name }]); } }, "danger"),
      );
      side.append(actions);
    } else if (st.pendingFlow) {
      side.append(el("h4", `새 플로 ${st.pendingFlow}`), el("p", "노드 오른쪽 출구(●)에서 다른 노드로 끌어 첫 연결을 만드세요.", "orch-muted"));
    }
    // groups
    side.append(el("h4", "그룹"));
    for (const g of o.groups) {
      const row = button(`▣ ${g.name} · ${g.members.length}개 노드${g.preprompt ? " · " + clip(g.preprompt, 24) : ""}`, () => { st.sel = { type: "group", name: g.name }; render(); }, "orch-row");
      side.append(row);
    }
    side.append(button("＋ 그룹", () => {
      const name = prompt("그룹 이름", freshName(o, "Group"));
      if (name) edit([{ op: "add_group", name: name.trim(), members: [], preprompt: "" }], { type: "group", name: name.trim() });
    }, "orch-add-row"));
    // cache prompts
    side.append(el("h4", "캐시 프롬프트"));
    side.append(el("p", "MCP 세션마다 첫 단계에 한 번만 에이전트에게 전달됩니다.", "orch-muted"));
    for (const c of o.caches) {
      const row = el("div", undefined, "orch-cache");
      row.append(el("span", `⟳ ${c.name}: ${clip(c.source, 40)}`),
        button("×", () => edit([{ op: "remove_cache", name: c.name }]), "orch-x"));
      side.append(row);
    }
    side.append(button("＋ 캐시 프롬프트", () => {
      const text = prompt("세션에 한 번 전달할 프롬프트");
      if (text) edit([{ op: "add_cache", name: freshName(o, "cache"), text }]);
    }, "orch-add-row"));
  }

  // ------------------------------------------------------------------ pointer interaction
  function world(evt) {
    const r = els.svg.getBoundingClientRect();
    return [(evt.clientX - r.left - st.view.x) / st.view.k, (evt.clientY - r.top - st.view.y) / st.view.k];
  }

  function onPointerDown(evt) {
    if (evt.button !== 0) return;
    els.svg.focus({ preventScroll: true });
    const t = evt.target;
    const port = t.closest?.(".port.out");
    const node = t.closest?.("[data-node]");
    const edge = t.closest?.("[data-edge]");
    const group = t.closest?.("[data-group]");
    els.svg.setPointerCapture(evt.pointerId);
    if (port) {
      st.drag = { type: "link", from: port.dataset.node, port: port.dataset.port || null, to: null };
    } else if (node) {
      const name = node.dataset.node;
      st.drag = { type: "node", name, start: world(evt), origin: [...st.pos[name]], moved: false };
    } else if (edge) {
      const [from, p, to] = JSON.parse(edge.dataset.edge);
      st.sel = { type: "edge", from, port: p, to };
      st.drag = null;
      render();
    } else if (group) {
      st.sel = { type: "group", name: group.dataset.group };
      st.drag = null;
      render();
    } else {
      st.drag = { type: "pan", start: [evt.clientX, evt.clientY], origin: { ...st.view }, moved: false };
    }
  }

  function onPointerMove(evt) {
    const d = st.drag;
    if (!d) return;
    if (d.type === "pan") {
      st.view.x = d.origin.x + evt.clientX - d.start[0];
      st.view.y = d.origin.y + evt.clientY - d.start[1];
      d.moved = d.moved || Math.abs(evt.clientX - d.start[0]) + Math.abs(evt.clientY - d.start[1]) > 3;
      renderGraph();
    } else if (d.type === "node") {
      const [wx, wy] = world(evt);
      const dx = wx - d.start[0];
      const dy = wy - d.start[1];
      if (Math.abs(dx) + Math.abs(dy) > 3) d.moved = true;
      if (d.moved) {
        st.moved[d.name] = [d.origin[0] + dx, d.origin[1] + dy];
        renderGraph();
      }
    } else if (d.type === "link") {
      d.to = world(evt);
      renderGraph();
    }
  }

  function onPointerUp(evt) {
    const d = st.drag;
    st.drag = null;
    if (!d) return;
    const o = current();
    if (d.type === "pan") {
      if (!d.moved && st.sel) { st.sel = null; render(); }
      return;
    }
    if (d.type === "node") {
      if (d.moved) {
        edit([{ op: "set_layout", positions: livePositions(o) }]);
      } else {
        st.sel = { type: "node", name: d.name };
        render();
      }
      return;
    }
    if (d.type === "link") {
      const target = document.elementFromPoint(evt.clientX, evt.clientY)?.closest?.("[data-node]");
      const to = target?.dataset.node;
      renderGraph();
      if (!to || to === d.from) return;
      const flow = st.flow || st.pendingFlow;
      if (!flow) {
        const name = prompt("이 연결을 넣을 새 플로 이름", freshName(o, "flow"));
        if (!name) return;
        st.flow = name.trim();
        st.pendingFlow = st.flow;
      }
      edit([{ op: "set_layout", positions: livePositions(o) },
        { op: "add_edge", flow: st.flow, from: d.from, port: d.port || undefined, to }]);
    }
  }

  function onWheel(evt) {
    evt.preventDefault();
    const r = els.svg.getBoundingClientRect();
    const mx = evt.clientX - r.left;
    const my = evt.clientY - r.top;
    const k = Math.max(0.3, Math.min(2.2, st.view.k * (evt.deltaY < 0 ? 1.1 : 1 / 1.1)));
    st.view.x = mx - ((mx - st.view.x) * k) / st.view.k;
    st.view.y = my - ((my - st.view.y) * k) / st.view.k;
    st.view.k = k;
    renderGraph();
  }

  function onKey(evt) {
    if (evt.key !== "Delete" && evt.key !== "Backspace") return;
    const s = st.sel;
    if (!s) return;
    evt.preventDefault();
    if (s.type === "node") edit([{ op: "remove_node", name: s.name }], null);
    else if (s.type === "edge") edit([{ op: "remove_edge", flow: st.flow, from: s.from, port: s.port || undefined, to: s.to }], null);
    else if (s.type === "group") edit([{ op: "remove_group", name: s.name }], null);
  }

  return { mount, show, redraw, highlightLine, _state: st };
})();
