"use strict";

/* Tutorial mode: pick a track and chapter, then follow its steps in a dock while speech bubbles
 * point at code lines (across 1 or multiple columns) or at parts of the visualizer (stack,
 * variables, data structure / graph canvas, Lean goals, category diagram). A step may carry a
 * task checked against the real run, a Lean / .cat proof, or interactive diagnostic questions
 * (line-pinpointing, error/signal naming, root-cause diagnosis). */
window.QNBTutorial = (() => {
  const STORE_KEY = "qnb.tutorial.v1";
  /* Bubble targets in the right-hand panel: id per visualizer pane ("*" = any pane). */
  const TARGETS = {
    run: { "*": "run-file-viz" },
    controls: { python: "viz-py-next", lean: "viz-lean-next", category: "viz-cat-next" },
    slider: { python: "viz-py-slider", lean: "viz-lean-slider", category: "viz-cat-slider" },
    pipeline: { python: "viz-py-pipeline", lean: "viz-lean-pipeline", category: "viz-cat-pipeline" },
    explain: { "*": "viz-py-explain" },
    stack: { "*": "viz-py-stack" },
    heap: { "*": "viz-py-heap" },
    stdout: { "*": "viz-py-stdout" },
    structure: { "*": "viz-struct-canvas" },
    "graph-toggle": { "*": "viz-struct-mode-graph" },
    goals: { "*": "viz-lean-goals" },
    "lean-step": { "*": "viz-lean-step-box" },
    "lean-next": { "*": "viz-lean-next" },
    "cat-canvas": { "*": "viz-cat-canvas" },
    "cat-step": { "*": "viz-cat-step-box" },
    "cat-summary": { "*": "viz-cat-summary" },
    "cat-next": { "*": "viz-cat-next" },
  };

  let host = null;
  let dialog = null, dock = null, layer = null;
  let activeLang = null;
  const st = {
    lang: null, chapter: null, stepIdx: 0, stepStartedAt: 0,
    result: null, resultAt: 0, vizStep: null,
    status: null, feedback: "", dismissed: new Set(), collapsed: false, running: false,
    answers: {}, quizPassed: false,
  };
  let repositionTimer = null;

  const $ = (id) => document.getElementById(id);
  const el = (tag, text, cls) => {
    const node = document.createElement(tag);
    if (text !== undefined && text !== null) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  };
  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  /* Minimal markup for tutorial text: `code`, **bold**, line breaks. Input is escaped first. */
  const rich = (s) => esc(s || "")
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/\n/g, "<br>");
  const richNode = (tag, text, cls) => {
    const node = el(tag, null, cls);
    node.innerHTML = rich(text);
    return node;
  };

  /* ------------------------------ progress ------------------------------ */

  function loadProgress() {
    try { return JSON.parse(localStorage.getItem(STORE_KEY)) || { chapters: {} }; }
    catch { return { chapters: {} }; }
  }
  function saveProgress(update) {
    const data = loadProgress();
    update(data);
    try { localStorage.setItem(STORE_KEY, JSON.stringify(data)); } catch { /* private mode */ }
  }
  const chapterProgress = (id) => loadProgress().chapters[id] || {};

  /* ------------------------------ context & diagnostic checks ------------------------------ */

  const plain = (v, heap) => {
    if (!v) return undefined;
    if (v.kind === "prim") return v.value;
    if (v.kind === "repr") {
      const n = Number(v.text);
      return Number.isFinite(n) && String(v.text).trim() !== "" ? n : v.text;
    }
    if (v.kind === "ref") {
      const obj = heap?.[v.id];
      if (!obj) return { type: "?", length: 0, items: [] };
      return {
        type: obj.type, length: obj.length ?? (obj.items || obj.fields || []).length,
        items: (obj.items || []).map((x) => plain(x, heap)),
        fields: Object.fromEntries((obj.fields || []).map(([k, x]) => [String(k).replace(/^"(.*)"$/, "$1"), plain(x, heap)])),
      };
    }
    return undefined;
  };

  /* What a task's check() sees: the last run, the visualizer step on screen and the code. */
  function buildContext({ result = null, step = null, code = "", fresh = false }) {
    const viz = result?.visualization || null;
    const frames = [...(step?.stack || [])].reverse();
    const raw = (name) => {
      for (const frame of frames) if (frame.locals && name in frame.locals) return frame.locals[name];
      return undefined;
    };
    const local = (name) => plain(raw(name), step?.heap);
    const outputs = result?.outputs || [];
    const stdout = outputs.filter((o) => o.name !== "stderr").map((o) => o.text || "").join("");
    const stderr = outputs.filter((o) => o.name === "stderr").map((o) => o.text || "").join("");
    const errStep = [...(viz?.steps || [])].reverse().find((s) => s.error || s.signal);
    const lastError = viz?.error || errStep?.error || "";
    const signal = errStep?.signal || null;
    return {
      ran: Boolean(result),
      fresh: Boolean(result) && fresh,
      ok: Boolean(result) && (viz?.ok ?? result.exitCode === 0),
      result, viz, stdout, stderr, lastError, signal, code,
      step, event: step?.event, line: step?.line, depth: step?.stack?.length || 0,
      local,
      len: (name) => { const v = local(name); return v && typeof v === "object" ? v.length : undefined; },
      items: (name) => { const v = local(name); return v && typeof v === "object" ? v.items : undefined; },
      field: (name, key) => { const v = local(name); return v && typeof v === "object" ? v.fields?.[key] : undefined; },
    };
  }

  /* Pure validator for step.task.questions (used both live and in unit tests). */
  function evaluateQuestions(questions, answers = {}, resolveLine = () => null) {
    for (const q of questions || []) {
      const ans = answers[q.id];
      if (q.kind === "line") {
        const expected = resolveLine(q.at, q.file);
        const val = Number(ans);
        if (ans === undefined || ans === null || String(ans).trim() === "" || !Number.isInteger(val) || val < 1) {
          return { ok: false, id: q.id, msg: "문제가 발생하는 줄 번호를 편집기에서 클릭하거나 직접 입력하세요." };
        }
        if (val !== expected) {
          for (const w of q.wrongAt || []) {
            if (val === resolveLine(w.at, q.file)) return { ok: false, id: q.id, msg: w.msg };
          }
          return {
            ok: false, id: q.id,
            msg: q.wrongMsg || `${val}행이 아닙니다. 실행 단계와 예외 위치를 확인해 정확한 줄 번호를 찾으세요.`,
          };
        }
      } else if (q.kind === "text") {
        const raw = String(ans ?? "").trim();
        if (!raw) return { ok: false, id: q.id, msg: "정확한 에러명 또는 키워드를 입력하세요." };
        const norm = q.caseSensitive ? raw : raw.toLowerCase();
        const accepts = (q.accept || []).map((a) => (q.caseSensitive ? String(a).trim() : String(a).trim().toLowerCase()));
        const matched = accepts.some((acc) => norm === acc || (q.substringMatch && norm.includes(acc)));
        if (!matched) {
          return {
            ok: false, id: q.id,
            msg: q.wrongMsg || `\`${raw}\`는 정확한 에러명/키워드가 아닙니다. 출력이나 예외 설명을 다시 확인하세요.`,
          };
        }
      } else if (q.kind === "choice") {
        if (ans === undefined || ans === null || ans === "") {
          return { ok: false, id: q.id, msg: "원인 보기를 하나 선택하세요." };
        }
        const idx = Number(ans);
        if (idx !== q.answer) {
          return { ok: false, id: q.id, msg: q.explanations?.[idx] || "선택한 보기는 정확한 원인이 아닙니다." };
        }
      }
    }
    return { ok: true, msg: "" };
  }

  function context() {
    const viz = st.result?.visualization || null;
    const shown = st.vizStep && (!viz || st.vizStep.viz === viz || st.vizStep.kind === viz.kind) ? st.vizStep.step : null;
    const targetFile = currentStep()?.runFile || st.chapter.file;
    return buildContext({
      result: st.result, step: shown, fresh: st.resultAt > st.stepStartedAt,
      code: (host?.fileText(targetFile) ?? st.chapter.code) || "",
    });
  }

  function markStepPassed() {
    st.status = "passed";
    st.feedback = "";
    saveProgress((d) => {
      const p = d.chapters[st.chapter.id] ||= {};
      p.step = Math.max(p.step || 0, st.stepIdx);
      p.passed = { ...(p.passed || {}), [st.stepIdx]: true };
    });
  }

  function evaluate() {
    const step = currentStep();
    if (!step?.task) { st.status = null; st.feedback = ""; return; }
    if (st.status === "passed") return;
    if (step.task.questions?.length && !st.quizPassed) {
      st.status = "pending";
      return;
    }
    if (!step.task.check) {
      if (st.quizPassed) markStepPassed();
      return;
    }
    let verdict;
    try { verdict = step.task.check(context()); }
    catch (error) { verdict = "검사 중 오류: " + error.message; }
    if (verdict === true) {
      markStepPassed();
    } else {
      st.status = "pending";
      st.feedback = typeof verdict === "string" ? verdict : "";
    }
  }

  function checkQuiz() {
    const step = currentStep();
    if (!step?.task?.questions?.length) return;
    const res = evaluateQuestions(step.task.questions, st.answers, (at, file) => findLine(at, file));
    if (!res.ok) {
      st.quizPassed = false;
      st.status = "pending";
      st.feedback = res.msg;
    } else {
      st.quizPassed = true;
      st.feedback = "";
      evaluate();
      if (st.status !== "passed") {
        st.feedback = "✓ 진단 정답입니다! 이제 할 일(코드 실행·수정)을 마무리하세요.";
      }
    }
    renderDock();
  }

  /* ------------------------------ chapter flow ------------------------------ */

  const currentStep = () => st.chapter?.steps[st.stepIdx] || null;
  const languageOf = (chapter) => window.QNBTutorialData.languages.find((l) => l.chapters.includes(chapter));
  const paneOfFile = (filePath) => (
    filePath?.endsWith(".lean") ? "lean"
      : filePath?.endsWith(".cat") ? "category"
        : "python"
  );

  async function startChapter(lang, chapter, { resume = false } = {}) {
    dialog?.close();
    st.lang = lang;
    st.chapter = chapter;
    st.result = null; st.resultAt = 0; st.vizStep = null;
    const saved = chapterProgress(chapter.id);
    st.stepIdx = resume ? Math.min(saved.step || 0, chapter.steps.length - 1) : 0;
    let ok = false;
    const allFiles = [{ file: chapter.file, code: chapter.code }, ...(chapter.extraFiles || [])];
    await host.runTask(async () => {
      for (const entry of allFiles) {
        const dir = entry.file.slice(0, entry.file.lastIndexOf("/"));
        await host.ensureDir(dir);
        const exists = resume && await host.pathExists(entry.file);
        if (!exists) await host.writeOrUpdateFile(entry.file, entry.code);
      }
      await host.refreshExplorer();
      if ((chapter.columns || []).length >= 2 && host.openFilesInColumns) {
        await host.openFilesInColumns(chapter.columns, { focusPath: chapter.file });
      } else {
        host.setEditorColumnCount?.(1);
        await host.openFile(chapter.file);
      }
      ok = true;
    });
    if (!ok) return;
    window.QNBVisualizer?.setStudioVisible?.(true);
    enterStep(st.stepIdx);
  }

  function enterStep(index) {
    const chapter = st.chapter;
    st.stepIdx = Math.max(0, Math.min(chapter.steps.length - 1, index));
    st.stepStartedAt = Date.now();
    st.status = null; st.feedback = ""; st.dismissed = new Set();
    st.answers = {}; st.quizPassed = false;
    const step = currentStep();
    saveProgress((d) => {
      const p = d.chapters[chapter.id] ||= {};
      p.step = Math.max(p.step || 0, st.stepIdx);
      p.at = Date.now();
      d.last = chapter.id;
    });
    if ((step.columns || []).length >= 2 && host.openFilesInColumns) {
      host.openFilesInColumns(step.columns, { focusPath: step.focusFile || chapter.file });
    }
    if (step.pane) window.QNBVisualizer?.switchPane?.(step.pane);
    if (step.structMode) window.QNBVisualizer?.setStructMode?.(step.structMode);
    if (step.jump && st.result?.visualization) {
      window.QNBVisualizer?.jumpToStep?.(st.result.visualization.kind, step.jump);
    }
    const firstLine = (step.bubbles || []).find((b) => b.at);
    if (firstLine) {
      const targetFile = firstLine.file || chapter.file;
      const line = findLine(firstLine.at, targetFile);
      if (line) host.highlightLine(targetFile, null, line, "tutorial", true);
    }
    evaluate();
    renderDock();
    renderBubbles();
  }

  function finishChapter() {
    saveProgress((d) => {
      const p = d.chapters[st.chapter.id] ||= {};
      p.done = true;
      p.step = st.chapter.steps.length - 1;
    });
    st.status = "complete";
    clearBubbles();
    renderDock();
  }

  function exitTutorial() {
    st.chapter = null;
    clearBubbles();
    dock.hidden = true;
  }

  async function runFile() {
    if (!st.chapter || st.running) return;
    const targetFile = currentStep()?.runFile || st.chapter.file;
    st.running = true;
    renderDock();
    try {
      await host.openFile(targetFile);
      await host.runPlainFile(targetFile);
    } finally {
      st.running = false;
      renderDock();
    }
  }

  function applySolution() {
    const sol = currentStep()?.task?.solution;
    if (!sol) return;
    const patches = Array.isArray(sol[0])
      ? sol.map(([find, replace]) => ({ file: st.chapter.file, find, replace }))
      : Array.isArray(sol)
        ? [{ file: st.chapter.file, find: sol[0], replace: sol[1] }]
        : [{ file: sol.file || st.chapter.file, find: sol.find, replace: sol.replace }];
    let allOk = true;
    for (const p of patches) {
      if (!host.replaceText(p.file, p.find, p.replace)) { allOk = false; break; }
    }
    if (allOk) {
      st.feedback = "정답 코드를 적용했습니다. ▶ 실행으로 검증하세요.";
    } else {
      st.feedback = "현재 코드에서 바꿀 부분을 찾지 못했습니다. ‘처음부터’로 다시 시작하거나 직접 고쳐 보세요.";
    }
    renderDock();
  }

  /* ------------------------------ events from the app ------------------------------ */

  function onRunResult(event) {
    const { path, result } = event.detail || {};
    if (!st.chapter) return;
    const targetFile = currentStep()?.runFile || st.chapter.file;
    if (path !== targetFile && path !== st.chapter.file) return;
    st.result = result;
    st.resultAt = Date.now();
    const step = currentStep();
    if (result?.visualization && step?.jump) {
      setTimeout(() => window.QNBVisualizer?.jumpToStep?.(result.visualization.kind, step.jump), 60);
    }
    if (step?.pane) setTimeout(() => window.QNBVisualizer?.switchPane?.(step.pane), 30);
    if (step?.structMode) setTimeout(() => window.QNBVisualizer?.setStructMode?.(step.structMode), 40);
    evaluate();
    renderDock();
  }

  function onVizStep(event) {
    if (!st.chapter) return;
    st.vizStep = event.detail;
    if (st.status !== "passed") {
      evaluate();
      renderDock();
    }
  }

  function onCursorLine(event) {
    if (!st.chapter || st.collapsed || st.status === "complete") return;
    const detail = event.detail;
    if (!detail?.isUserClick || st.quizPassed) return;
    const step = currentStep();
    const questions = step?.task?.questions;
    if (!questions?.length) return;
    for (const q of questions) {
      if (q.kind !== "line") continue;
      const targetFile = q.file || st.chapter.file;
      if (detail.path !== targetFile) continue;
      st.answers[q.id] = detail.line;
      const input = dock?.querySelector(`[data-q-line-id="${CSS.escape(q.id)}"]`);
      if (input) input.value = String(detail.line);
    }
  }

  /* ------------------------------ speech bubbles ------------------------------ */

  function findLine(at, file) {
    const [text, nth] = Array.isArray(at) ? at : [at, 1];
    const targetFile = file || st.chapter?.file;
    const fallback = targetFile === st.chapter?.file
      ? st.chapter?.code
      : st.chapter?.extraFiles?.find((f) => f.file === targetFile)?.code;
    const code = (host?.fileText(targetFile) ?? fallback) || "";
    let seen = 0;
    const lines = code.split("\n");
    for (let i = 0; i < lines.length; i++) {
      if (lines[i].includes(text) && ++seen === nth) return i + 1;
    }
    return null;
  }

  const visible = (node) => {
    if (!node || !node.isConnected) return null;
    const r = node.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return null;
    if (r.bottom < 0 || r.top > innerHeight || r.right < 0 || r.left > innerWidth) return null;
    return r;
  };

  function targetBox(bubble) {
    if (bubble.at) {
      const targetFile = bubble.file || st.chapter.file;
      const line = findLine(bubble.at, targetFile);
      const r = line && host.lineRect(targetFile, line);
      return r ? { left: r.left, right: Math.min(r.right, r.editorRight - 4), top: r.top, bottom: r.bottom, editorRight: r.editorRight, kind: "line", line } : null;
    }
    const name = bubble.target || "";
    if (name === "run") {
      const r = visible($("run-file-viz"))
        || visible(document.querySelector(".editor-col.active .col-run-btn"))
        || visible(document.querySelector(".editor-col .col-run-btn"));
      return r ? { left: r.left, right: r.right, top: r.top, bottom: r.bottom, kind: "panel" } : null;
    }
    if (name.startsWith("var:")) {
      const varName = name.slice(4);
      const rows = [...document.querySelectorAll("#viz-py-stack .viz-frame-card.top-frame .viz-var-row, #viz-py-stack .viz-var-row")];
      const row = rows.find((r) => r.querySelector(".viz-var-name")?.textContent === varName);
      const r = visible(row);
      return r ? { left: r.left, right: r.right, top: r.top, bottom: r.bottom, kind: "panel" } : null;
    }
    const spec = TARGETS[name];
    if (!spec) return null;
    const targetFile = currentStep()?.runFile || st.chapter.file;
    const pane = currentStep()?.pane || paneOfFile(targetFile);
    const id = spec[pane] || spec["*"];
    const r = visible($(id));
    return r ? { left: r.left, right: r.right, top: r.top, bottom: r.bottom, kind: "panel" } : null;
  }

  function clearBubbles() {
    layer?.replaceChildren();
    if (repositionTimer) { clearInterval(repositionTimer); repositionTimer = null; }
  }

  function renderBubbles() {
    clearBubbles();
    const step = currentStep();
    if (!step || st.collapsed || st.status === "complete") return;
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("class", "tut-leaders");
    svg.setAttribute("aria-hidden", "true");
    layer.append(svg);
    (step.bubbles || []).forEach((bubble, i) => {
      if (st.dismissed.has(i)) return;
      const node = el("div", null, "tut-bubble");
      node.dataset.index = String(i);
      const head = el("div", null, "tut-bubble-head");
      head.append(el("span", String(i + 1), "tut-bubble-num"));
      const close = el("button", "×", "tut-bubble-close");
      close.type = "button";
      close.title = "이 말풍선 닫기";
      close.onclick = () => { st.dismissed.add(i); renderBubbles(); renderDock(); };
      head.append(close);
      node.append(head, richNode("div", bubble.text, "tut-bubble-text"));
      const ring = el("div", null, "tut-ring");
      ring.dataset.index = String(i);
      layer.append(ring, node);
    });
    positionBubbles();
    repositionTimer = setInterval(positionBubbles, 150);
  }

  /* Bubbles sit beside their target: code bubbles line up at the editor's right edge (so the code
     stays readable) with a dashed leader to the line; panel bubbles sit left of the panel. Overlapping
     bubbles are pushed down; a bubble whose target is hidden waits above the dock. */
  function positionBubbles() {
    if (!layer || !st.chapter) return;
    const step = currentStep();
    const placed = [];
    const margin = 10, gap = 18;
    const dockRect = dock && !dock.hidden ? dock.getBoundingClientRect() : null;
    let floatY = dockRect ? dockRect.top - 10 : innerHeight - 20;
    const svg = layer.querySelector("svg.tut-leaders");
    const leaders = [];
    for (const node of layer.querySelectorAll(".tut-bubble")) {
      const i = Number(node.dataset.index);
      const bubble = step.bubbles[i];
      const ring = layer.querySelector(`.tut-ring[data-index="${i}"]`);
      const box = targetBox(bubble);
      const w = node.offsetWidth, h = node.offsetHeight;
      let left, top, side;
      if (!box) {
        side = "none";
        left = dockRect ? dockRect.left : margin;
        floatY -= h + 8;
        top = Math.max(margin, floatY);
        node.classList.add("detached");
        node.title = bubble.at ? "코드 줄이 화면에 보이면 그 옆으로 이동합니다." : "가리키는 패널이 열리면 그 옆으로 이동합니다.";
        ring.hidden = true;
      } else {
        node.classList.remove("detached");
        node.title = "";
        const cy = (box.top + box.bottom) / 2;
        if (box.kind === "line" && box.right + gap + w < innerWidth - margin) {
          side = "right";
          left = Math.max(box.right + gap, Math.min(box.editorRight - w - 14, innerWidth - w - margin));
          top = cy - 18;
        } else if (box.left - gap - w > margin) { side = "left"; left = box.left - gap - w; top = Math.min(cy, box.top + 40) - 18; }
        else if (box.bottom + gap + h < innerHeight - margin) { side = "below"; left = box.left + 12; top = box.bottom + gap; }
        else { side = "above"; left = box.left + 12; top = box.top - gap - h; }
        left = Math.max(margin, Math.min(innerWidth - w - margin, left));
        top = Math.max(margin, Math.min(innerHeight - h - margin, top));
        for (let pass = 0; pass < 3; pass++) {
          for (const p of placed) {
            if (left < p.right && left + w > p.left && top < p.bottom + 6 && top + h > p.top - 6) top = p.bottom + 8;
          }
        }
        ring.hidden = box.kind === "line";
        if (box.kind !== "line") Object.assign(ring.style, {
          left: box.left - 4 + "px", top: box.top - 4 + "px",
          width: box.right - box.left + 8 + "px", height: box.bottom - box.top + 8 + "px",
        });
        const horizontal = side === "right" || side === "left";
        const ax = horizontal ? 0 : Math.max(14, Math.min(w - 14, (box.left + box.right) / 2 - left));
        const ay = horizontal ? Math.max(14, Math.min(h - 14, cy - top)) : 0;
        node.style.setProperty("--arrow-x", ax + "px");
        node.style.setProperty("--arrow-y", ay + "px");
        const tip = side === "right" ? [left - 6, top + ay] : side === "left" ? [left + w + 6, top + ay]
          : side === "below" ? [left + ax, top - 6] : [left + ax, top + h + 6];
        const anchor = side === "right" ? [box.right + 4, cy] : side === "left" ? [box.left - 4, Math.max(box.top + 6, Math.min(box.bottom - 6, tip[1]))]
          : side === "below" ? [tip[0], box.bottom + 2] : [tip[0], box.top - 2];
        if (Math.hypot(tip[0] - anchor[0], tip[1] - anchor[1]) > 8) leaders.push([anchor, tip]);
      }
      node.dataset.side = side;
      node.style.left = left + "px";
      node.style.top = top + "px";
      placed.push({ left, top, right: left + w, bottom: top + h });
    }
    if (svg) {
      svg.replaceChildren(...leaders.map(([a, b]) => {
        const line = document.createElementNS("http://www.w3.org/2000/svg", "path");
        line.setAttribute("d", `M${a[0]},${a[1]} L${b[0]},${b[1]}`);
        const dot = document.createElementNS("http://www.w3.org/2000/svg", "circle");
        dot.setAttribute("cx", a[0]); dot.setAttribute("cy", a[1]); dot.setAttribute("r", "3.5");
        const g = document.createElementNS("http://www.w3.org/2000/svg", "g");
        g.append(line, dot);
        return g;
      }));
    }
  }

  /* ------------------------------ dock ------------------------------ */

  function button(label, onClick, cls = "") {
    const b = el("button", label, cls);
    b.type = "button";
    b.onclick = onClick;
    return b;
  }

  function renderQuestions(questions, locked) {
    const wrap = el("div", null, "tut-questions");
    for (const q of questions) {
      const box = el("div", null, "tut-q-item" + (locked ? " ok" : ""));
      box.append(richNode("div", q.label, "tut-q-label"));
      if (q.kind === "line") {
        const row = el("div", null, "tut-q-line-row");
        const input = document.createElement("input");
        input.type = "number";
        input.min = "1";
        input.className = "tut-q-input";
        input.placeholder = "줄 번호";
        input.dataset.qLineId = q.id;
        input.disabled = locked;
        if (st.answers[q.id] !== undefined) input.value = String(st.answers[q.id]);
        input.addEventListener("input", () => { st.answers[q.id] = input.value; });
        input.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); checkQuiz(); } });
        row.append(input, el("span", "편집기에서 줄 클릭 시 자동 입력", "tut-q-hint-inline"));
        box.append(row);
      } else if (q.kind === "text") {
        const input = document.createElement("input");
        input.type = "text";
        input.className = "tut-q-input";
        input.placeholder = q.placeholder || "정확한 에러명/키워드 입력";
        input.autocomplete = "off";
        input.spellcheck = false;
        input.disabled = locked;
        if (st.answers[q.id] !== undefined) input.value = String(st.answers[q.id]);
        input.addEventListener("input", () => { st.answers[q.id] = input.value; });
        input.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); checkQuiz(); } });
        box.append(input);
      } else if (q.kind === "choice") {
        const list = el("div", null, "tut-q-choices");
        (q.options || []).forEach((opt, idx) => {
          const lbl = document.createElement("label");
          const chosen = st.answers[q.id] !== undefined && Number(st.answers[q.id]) === idx;
          lbl.className = "tut-q-choice" + (chosen ? " selected" : "");
          const radio = document.createElement("input");
          radio.type = "radio";
          radio.name = `tut-q-${q.id}`;
          radio.value = String(idx);
          radio.checked = chosen;
          radio.disabled = locked;
          radio.addEventListener("change", () => {
            st.answers[q.id] = idx;
            for (const c of list.querySelectorAll(".tut-q-choice")) c.classList.remove("selected");
            lbl.classList.add("selected");
          });
          lbl.append(radio, richNode("span", opt));
          list.append(lbl);
        });
        box.append(list);
      }
      wrap.append(box);
    }
    return wrap;
  }

  function renderDock() {
    if (!dock) return;
    const ch = st.chapter;
    dock.hidden = !ch;
    if (!ch) return;
    const lang = languageOf(ch);
    dock.classList.toggle("collapsed", st.collapsed);
    const head = el("div", null, "tut-dock-head");
    head.append(
      el("span", `${lang.icon} ${lang.label}`, "tut-dock-lang"),
      el("strong", ch.title, "tut-dock-title"),
      button(st.collapsed ? "▴" : "▾", () => { st.collapsed = !st.collapsed; renderDock(); renderBubbles(); }, "tut-icon-btn"),
      button("×", exitTutorial, "tut-icon-btn"),
    );
    head.lastChild.title = "튜토리얼 종료";
    head.children[2].title = st.collapsed ? "펼치기" : "접기";
    const children = [head];
    if (!st.collapsed) {
      if (st.status === "complete") {
        children.push(completeView(lang, ch));
      } else {
        children.push(stepView(ch));
      }
    }
    dock.replaceChildren(...children);
  }

  function stepView(ch) {
    const step = currentStep();
    const body = el("div", null, "tut-dock-body");
    const dots = el("div", null, "tut-dots");
    const progress = chapterProgress(ch.id);
    ch.steps.forEach((s, i) => {
      const dot = button("", () => enterStep(i), "tut-dot" + (i === st.stepIdx ? " current" : "") + (progress.passed?.[i] ? " passed" : ""));
      dot.title = `${i + 1}. ${s.title}`;
      dot.disabled = i > (progress.step || 0) && i !== st.stepIdx;
      dots.append(dot);
    });
    body.append(dots, el("div", `${st.stepIdx + 1} / ${ch.steps.length}단계 · ${step.title}`, "tut-step-title"), richNode("p", step.text, "tut-step-text"));
    if (step.bubbles?.length && st.dismissed.size) {
      body.append(button(`💬 말풍선 다시 보기 (${step.bubbles.length})`, () => { st.dismissed.clear(); renderBubbles(); renderDock(); }, "tut-link-btn"));
    }
    if (step.task) {
      const passed = st.status === "passed";
      const hasQuiz = Boolean(step.task.questions?.length);
      const quizLocked = passed || st.quizPassed;
      const task = el("div", null, "tut-task" + (passed ? " passed" : ""));
      task.append(el("span", passed ? "✓ 완료" : "할 일", "tut-task-badge"), richNode("div", step.task.prompt, "tut-task-prompt"));
      if (hasQuiz) task.append(renderQuestions(step.task.questions, quizLocked));
      if (!passed && st.feedback) task.append(richNode("div", st.feedback, "tut-task-feedback"));
      const tools = el("div", null, "tut-task-tools");
      if (!passed && hasQuiz && !st.quizPassed) {
        tools.append(button("✓ 진단 확인", checkQuiz, "tut-link-btn"));
      }
      if (!passed && step.task.hint) {
        tools.append(button("💡 힌트", (e) => { e.currentTarget.replaceWith(richNode("div", step.task.hint, "tut-task-hint")); }, "tut-link-btn"));
      }
      if (!passed && step.task.solution && (!hasQuiz || st.quizPassed)) {
        tools.append(button("정답 적용", applySolution, "tut-link-btn"));
      }
      if (tools.childElementCount) task.append(tools);
      body.append(task);
    }
    const nav = el("div", null, "tut-nav");
    const prev = button("◀ 이전", () => enterStep(st.stepIdx - 1), "quiet");
    prev.disabled = st.stepIdx === 0;
    const run = button(st.running ? "⏳ 실행 중…" : "▶ 실행", runFile, "quiet tut-run");
    run.disabled = st.running;
    const last = st.stepIdx === ch.steps.length - 1;
    const canGo = !step.task || st.status === "passed";
    const next = button(last ? "챕터 완료 ✓" : "다음 ▶", () => (last ? finishChapter() : enterStep(st.stepIdx + 1)), "primary");
    next.disabled = !canGo;
    if (!canGo) next.title = "할 일을 완료하면 다음 단계로 갈 수 있습니다.";
    nav.append(prev, run, button("목차", () => openDialog(languageOf(ch).id), "quiet"), next);
    body.append(nav);
    return body;
  }

  function completeView(lang, ch) {
    const body = el("div", null, "tut-dock-body tut-complete");
    const idx = lang.chapters.indexOf(ch);
    const nextChapter = lang.chapters[idx + 1];
    body.append(el("div", "🎉", "tut-complete-icon"), el("strong", `${ch.title} 완료!`), el("p", nextChapter ? `다음 챕터: ${nextChapter.title}` : `${lang.label} 튜토리얼을 모두 마쳤습니다.`, "tut-step-text"));
    const nav = el("div", null, "tut-nav");
    nav.append(button("다시 보기", () => { st.status = null; enterStep(0); }, "quiet"), button("목차", () => openDialog(lang.id), "quiet"));
    if (nextChapter) nav.append(button("다음 챕터 ▶", () => startChapter(lang, nextChapter), "primary"));
    body.append(nav);
    return body;
  }

  /* ------------------------------ chapter picker ------------------------------ */

  function openDialog(langId) {
    const langs = window.QNBTutorialData.languages;
    activeLang = langs.find((l) => l.id === langId) || activeLang || langs[0];
    renderDialog();
    if (!dialog.open) dialog.showModal();
  }

  function renderDialog() {
    const langs = window.QNBTutorialData.languages;
    const tabs = el("div", null, "tut-lang-tabs");
    tabs.setAttribute("role", "tablist");
    for (const lang of langs) {
      const done = lang.chapters.filter((c) => chapterProgress(c.id).done).length;
      const tab = button("", () => { activeLang = lang; renderDialog(); }, "tut-lang-tab" + (lang === activeLang ? " active" : ""));
      tab.setAttribute("role", "tab");
      tab.setAttribute("aria-selected", String(lang === activeLang));
      tab.append(el("span", lang.icon, "tut-lang-icon"), el("span", lang.label), el("small", `${done}/${lang.chapters.length}`, "tut-lang-count"));
      tabs.append(tab);
    }
    const list = el("div", null, "tut-chapter-list");
    list.append(el("p", activeLang.intro, "ws-note"));
    for (const chapter of activeLang.chapters) {
      const p = chapterProgress(chapter.id);
      const card = el("article", null, "tut-chapter" + (p.done ? " done" : ""));
      const info = el("div", null, "tut-chapter-info");
      const headRow = el("div", null, "tut-chapter-head");
      headRow.append(el("h3", chapter.title));
      if (chapter.tag) headRow.append(el("span", chapter.tag, "tut-chapter-tag"));
      info.append(headRow, el("p", chapter.summary));
      const meta = el("div", null, "tut-chapter-meta");
      const colsNote = chapter.columns?.length >= 2 ? ` · ${chapter.columns.length}열` : "";
      meta.append(el("span", `${chapter.steps.length}단계${colsNote} · 말풍선 ${chapter.steps.reduce((n, s) => n + (s.bubbles?.length || 0), 0)}개`), el("code", chapter.file));
      if (p.done) meta.append(el("span", "✓ 완료", "tut-chapter-done"));
      else if (p.step) meta.append(el("span", `진행 중 · ${p.step + 1}단계`, "tut-chapter-progress"));
      info.append(meta);
      const actions = el("div", null, "tut-chapter-actions");
      if (p.step && !p.done) actions.append(button("이어서", () => startChapter(activeLang, chapter, { resume: true }), "primary"));
      actions.append(button(p.step || p.done ? "처음부터" : "시작", () => startChapter(activeLang, chapter), p.step && !p.done ? "quiet" : "primary"));
      card.append(info, actions);
      list.append(card);
    }
    const body = dialog.querySelector(".tut-dialog-body");
    body.replaceChildren(tabs, list);
  }

  function buildDialog() {
    dialog = el("dialog", null, "workspace-dialog tutorial-dialog");
    dialog.id = "tutorial-dialog";
    const head = el("div", null, "dialog-head");
    head.append(el("h2", "🎓 주제별 심화 튜토리얼"), button("×", () => dialog.close()));
    head.lastChild.setAttribute("aria-label", "닫기");
    const note = el("p", null, "ws-note");
    note.innerHTML = "챕터를 시작하면 <code>/tutorials/</code>에 실습 파일(필요 시 2열·3열 나란히)이 열리고, 말풍선이 코드와 오른쪽 시각화(변수 · 자료구조 · 증명 목표 · 범주 도식)를 가리킵니다. <strong>할 일</strong>은 실행·증명·오류 진단으로 검증해야 통과합니다.";
    dialog.append(head, note, el("div", null, "tut-dialog-body"));
    document.body.append(dialog);
  }

  /* ------------------------------ init ------------------------------ */

  function init(hostApi) {
    host = hostApi;
    if (!window.QNBTutorialData) return;
    buildDialog();
    dock = el("aside", null, "tut-dock");
    dock.hidden = true;
    dock.setAttribute("aria-label", "튜토리얼 진행");
    layer = el("div", null, "tut-layer");
    document.body.append(layer, dock);
    document.addEventListener("qnb:run-result", onRunResult);
    document.addEventListener("qnb:viz-step", onVizStep);
    document.addEventListener("qnb:cursor-line", onCursorLine);
    addEventListener("resize", () => positionBubbles());
    for (const id of ["tutorial-open", "viz-tutorial-shortcut"]) {
      const trigger = $(id);
      if (trigger) trigger.onclick = () => openDialog(st.chapter ? languageOf(st.chapter).id : null);
    }
  }

  return {
    init, open: openDialog, buildContext, evaluateQuestions,
    checkQuestions: evaluateQuestions,
    get active() { return Boolean(st.chapter); },
  };
})();
