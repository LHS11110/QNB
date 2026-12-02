"use strict";

/* "⑂ 분기 분석" pane: asks the server to decide with Z3, for every if / else if / loop of the open file,
 * whether each side can happen, and shows a concrete input (witness) for each. */
window.QNBBranch = (() => {
  const LANGS = { python: "python", cpp: "cpp", java: "java", javascript: "javascript", rust: "rust" };
  const EXT = { py: "python", c: "cpp", cc: "cpp", cpp: "cpp", cxx: "cpp", h: "cpp", hpp: "cpp", java: "java",
    js: "javascript", mjs: "javascript", cjs: "javascript", ts: "javascript", rs: "rust" };
  const VERDICT = {
    both: ["둘 다 가능", "ok", "참·거짓 모두 될 수 있습니다"],
    always: ["항상 참", "warn", "이 조건은 언제나 참입니다. 반대쪽(else)은 실행될 수 없습니다"],
    never: ["항상 거짓", "bad", "이 조건은 절대 참이 될 수 없습니다. 본문은 죽은 코드입니다"],
    unreachable: ["도달 불가", "bad", "이 조건문까지 오는 입력이 없습니다"],
    unknown: ["판정 불가", "muted", "시간 안에 Z3가 판정하지 못했습니다"],
  };
  const TERMINATES = {
    bounded: ["유한 반복", "ok", "모든 입력에서 정해진 횟수 안에 끝납니다"],
    ranking: ["종료 증명", "ok", "순위 함수가 매 반복 1 이상 줄고 0 이상을 유지하므로 반드시 끝납니다"],
    never: ["무한 루프 가능", "bad", "어떤 입력에서는 끝나지 않습니다"],
    unknown: ["종료 미확인", "muted", "종료를 증명하지도 반례를 찾지도 못했습니다"],
    unreachable: ["도달 불가", "bad", "이 반복문까지 오는 입력이 없습니다"],
  };
  const KIND = { if: "if", elif: "elif", "else if": "else if", while: "while", for: "for", loop: "loop", "do-while": "do-while" };

  let result = null;
  let analyzedText = null;
  let analyzedPath = null;
  let busy = false;
  let timer = null;
  let visible = false;

  const $id = (id) => document.getElementById(id);
  const el = (tag, text, cls) => {
    const node = document.createElement(tag);
    if (text !== undefined && text !== null) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  };

  function languageOf(path) {
    if (!path) return null;
    const lang = typeof fileLanguage === "function" ? fileLanguage(path) : null;
    if (LANGS[lang]) return LANGS[lang];
    return EXT[(path.split(".").pop() || "").toLowerCase()] || null;
  }

  function currentFile() {
    const path = typeof active === "string" ? active : null;
    if (!path) return null;
    const language = languageOf(path);
    const text = typeof studioHost !== "undefined" ? studioHost.fileText(path) : null;
    return { path, language, text };
  }

  function setStatus(text, kind = "") {
    const node = $id("viz-branch-status");
    node.textContent = text;
    node.dataset.kind = kind;
  }

  async function analyze(force = false) {
    const file = currentFile();
    if (!file || !file.language) {
      result = null;
      analyzedPath = file?.path || null;
      render();
      setStatus(file ? "Python · C/C++ · Java · JavaScript · Rust 파일에서 사용할 수 있습니다." : "파일을 열어 주세요.");
      return;
    }
    if (file.text === null || file.text === undefined) return;
    if (!force && file.path === analyzedPath && file.text === analyzedText) return;
    if (busy) return;
    busy = true;
    $id("viz-branch-run").disabled = true;
    setStatus("Z3로 분석하는 중…", "busy");
    try {
      const data = await api("/api/branch-analysis", { code: file.text, language: file.language, path: file.path });
      result = data;
      analyzedText = file.text;
      analyzedPath = file.path;
      const s = data.summary;
      studioHost.refreshVerification(file.path).catch(() => {});
      setStatus(`함수 ${data.functions.length}개 · 조건 ${s.branches}개 · 반복문 ${s.loops}개 · Z3 질의 ${data.solver.checks}회 · ${data.elapsed}초`, "done");
    } catch (error) {
      result = null;
      analyzedText = file.text;
      analyzedPath = file.path;
      setStatus(error.message || "분석하지 못했습니다.", "error");
    } finally {
      busy = false;
      $id("viz-branch-run").disabled = false;
      render();
    }
  }

  function jump(line, kind) {
    if (!analyzedPath || typeof studioHost === "undefined") return;
    studioHost.highlightLine(analyzedPath, null, line, kind, true);
  }

  function badge([label, tone, title]) {
    const node = el("span", label, "branch-badge " + tone);
    node.title = title;
    return node;
  }

  function witnessText(w) {
    if (!w) return "";
    const parts = w.params.map((p) => `${p.name} = ${p.value}`);
    if (!parts.length && w.others.length) parts.push(...w.others.slice(0, 3).map((o) => `${o.label} = ${o.value}`));
    return parts.length ? parts.join(", ") : "아무 입력";
  }

  function witnessChip(label, w, tone, fn) {
    const chip = el("span", undefined, "branch-witness " + tone);
    chip.append(el("b", label), el("code", witnessText(w)));
    const others = (w?.others || []).map((o) => `${o.label} = ${o.value}`);
    chip.title = (others.length ? "그 밖의 값: " + others.join(", ") + "\n" : "") + "Z3가 찾은 입력";
    if (result?.language === "rust" && fn && !fn.module && w?.params?.length === fn.params.length && fn.params.length) {
      const run = el("button", "▶", "branch-debug");
      run.type = "button";
      run.title = `이 입력으로 디버깅: ${fn.name}을(를) 진입점으로 골라 이 값으로 한 줄씩 실행합니다`;
      run.setAttribute("aria-label", run.title);
      run.onclick = async (event) => {
        event.stopPropagation();
        const values = Object.fromEntries(w.params.map((p) => [p.name, p.value]));
        const ok = await studioHost.debugRustFunction(analyzedPath, fn.name, values);
        if (!ok) setStatus(`${fn.name} 함수를 진입점으로 고를 수 없습니다.`, "error");
      };
      chip.append(run);
    }
    return chip;
  }

  function spanText(span) {
    if (!span) return "";
    return span[0] === span[1] ? `${span[0]}행` : `${span[0]}–${span[1]}행`;
  }

  function branchRow(b, fn) {
    const row = el("div", undefined, "branch-row");
    const verdict = VERDICT[b.verdict] || VERDICT.unknown;
    row.dataset.verdict = b.verdict;
    const head = el("div", undefined, "branch-head");
    head.append(el("span", `${b.line}`, "branch-line"), el("span", KIND[b.kind] || b.kind, "branch-kind"),
      el("code", b.text || "…", "branch-cond"), badge(verdict));
    row.append(head);
    const body = el("div", undefined, "branch-detail");
    if (b.trueWitness) body.append(witnessChip("참", b.trueWitness, "true", fn));
    if (b.falseWitness) body.append(witnessChip(b.hasElse ? "거짓 → else" : "거짓", b.falseWitness, "false", fn));
    if (b.verdict === "always" && (b.elseSpan || b.elseLine)) {
      body.append(el("span", `else 블록(${spanText(b.elseSpan) || b.elseLine + "행"})은 실행될 수 없습니다`, "branch-note bad"));
    } else if (b.verdict === "never" && b.thenSpan) {
      body.append(el("span", `본문(${spanText(b.thenSpan)})은 실행될 수 없습니다`, "branch-note bad"));
    } else if (b.verdict === "unreachable") {
      body.append(el("span", "앞선 조건 때문에 여기까지 오는 실행 경로가 없습니다", "branch-note bad"));
    }
    if (body.childElementCount) row.append(body);
    row.onclick = () => jump(b.line, b.verdict === "both" ? "solved" : b.verdict === "unknown" ? "active" : "error");
    return row;
  }

  function iterationText(lp) {
    if (!lp.reachable) return "";
    const min = lp.minIterations;
    const max = lp.maxIterations;
    if (lp.terminates === "never" && min === null) return "끝나지 않음";
    if (min !== null && max !== null) return min === max ? `정확히 ${min}회` : `${min}–${max}회`;
    if (min !== null) return `${min}회 이상${lp.beyondUnroll ? ` (입력에 따라 ${lp.unroll}회 넘게 가능)` : ""}`;
    return lp.beyondUnroll ? `${lp.unroll}회 넘게 반복` : "";
  }

  function loopRow(lp, fn) {
    const row = el("div", undefined, "branch-row loop");
    const term = TERMINATES[lp.terminates] || TERMINATES.unknown;
    row.dataset.verdict = lp.terminates;
    const head = el("div", undefined, "branch-head");
    head.append(el("span", `${lp.line}`, "branch-line"), el("span", KIND[lp.kind] || lp.kind, "branch-kind loop"),
      el("code", lp.text || "…", "branch-cond"), badge(term));
    const count = iterationText(lp);
    if (count) head.append(el("span", count, "branch-count"));
    row.append(head);
    const body = el("div", undefined, "branch-detail");
    if (lp.ranking) {
      const rank = el("span", undefined, "branch-note ok");
      rank.append("순위 함수 ", el("code", lp.ranking), " — 매 반복 줄어들고 0 이상");
      body.append(rank);
    }
    if (lp.infiniteWitness) body.append(witnessChip("무한 반복", lp.infiniteWitness, "false", fn));
    if (lp.canEnter && lp.enterWitness) body.append(witnessChip("진입", lp.enterWitness, "true", fn));
    if (lp.canSkip && lp.skipWitness) body.append(witnessChip("한 번도 안 돎", lp.skipWitness, "false", fn));
    if (!lp.canEnter && lp.reachable) body.append(el("span", `본문(${spanText(lp.span)})은 한 번도 실행되지 않습니다`, "branch-note bad"));
    if (lp.beyondUnroll && lp.beyondWitness && lp.terminates !== "never") {
      body.append(witnessChip(`${lp.unroll}회 초과`, lp.beyondWitness, "true", fn));
    }
    const examples = Object.entries(lp.iterationExamples || {});
    if (examples.length > 1 && lp.maxIterations !== null) {
      const [n, w] = examples[examples.length - 1];
      if (Number(n) !== lp.minIterations) body.append(witnessChip(`${n}회`, w, "true", fn));
    }
    if (lp.invariants?.length) {
      const inv = el("span", undefined, "branch-note muted");
      inv.append("불변식 ");
      lp.invariants.forEach((text, i) => { if (i) inv.append(", "); inv.append(el("code", text)); });
      body.append(inv);
    }
    if (body.childElementCount) row.append(body);
    row.onclick = () => jump(lp.line, lp.terminates === "never" || lp.terminates === "unreachable" ? "error" : "solved");
    return row;
  }

  function warningRow(w, fn) {
    const row = el("div", undefined, "branch-row warning");
    const head = el("div", undefined, "branch-head");
    head.append(el("span", `${w.line}`, "branch-line"), el("span", "⚠", "branch-kind warn"), el("span", w.message, "branch-cond plain"));
    row.append(head);
    if (w.witness) {
      const body = el("div", undefined, "branch-detail");
      body.append(witnessChip("반례", w.witness, "false", fn));
      row.append(body);
    }
    row.onclick = () => jump(w.line, "error");
    return row;
  }

  const EFFECT_TONE = { param: "bad", field: "bad", global: "bad", io: "warn", nondet: "warn", call: "muted", exception: "muted" };

  function effectsRow(fn) {
    const se = fn.sideEffects;
    const row = el("div", undefined, "branch-row effects");
    row.dataset.verdict = se.pure ? "pure" : "impure";
    const head = el("div", undefined, "branch-head");
    head.append(el("span", "", "branch-line"), el("span", "효과", "branch-kind effect"));
    head.append(se.pure
      ? badge(["순수 함수", "ok", "반환값 외에 밖에서 관찰할 수 있는 변화(상태 변경 · 입출력 · 난수 · 외부 호출)가 없습니다"])
      : badge([`부수 효과 ${se.effects.filter((e) => e.kind !== "exception").length}`, "bad", "함수 밖에서 관찰할 수 있는 변화를 일으킵니다"]));
    row.append(head);
    if (se.effects.length) {
      const body = el("div", undefined, "branch-detail");
      for (const e of se.effects) {
        const chip = el("span", undefined, "branch-effect " + (EFFECT_TONE[e.kind] || "muted"));
        chip.append(el("b", e.label), el("code", e.target));
        if (e.via?.length) chip.append(el("small", ` ← ${e.via.join(" → ")}`));
        chip.title = `${e.line}행${e.detail ? " · " + e.detail : ""}${e.via?.length ? " · 호출한 함수 안에서 일어남: " + e.via.join(" → ") : ""}`;
        chip.onclick = (event) => { event.stopPropagation(); jump(e.line, e.kind === "exception" ? "active" : "error"); };
        body.append(chip);
      }
      row.append(body);
    }
    row.onclick = () => jump(fn.line, se.pure ? "solved" : "error");
    return row;
  }

  const VERIFY_STATE = {
    verified: ["Lean 검증됨", "ok", "연결된 Lean 정리가 sorry 없이 통과했고, 그 뒤로 함수와 Lean 파일이 바뀌지 않았습니다"],
    unbound: ["미검증", "muted", "이 함수에 대응하는 Lean 정리가 연결되어 있지 않습니다"],
    failed: ["검증 실패", "bad", "연결된 Lean 정리가 통과하지 못했습니다"],
    "stale-code": ["함수 변경됨", "warn", "검증 뒤에 함수가 바뀌었습니다. 다시 검증하세요"],
    "stale-lean": ["Lean 재검사 중", "warn", "검증 뒤에 Lean 파일이 바뀌어 다시 검사하고 있습니다"],
    "missing-lean": ["Lean 파일 없음", "bad", "연결된 Lean 파일을 찾을 수 없습니다"],
  };
  const verifying = new Set();

  function verificationOf(fn) {
    if (fn.module || !analyzedPath || typeof studioHost === "undefined") return null;
    const state = studioHost.verificationFor(analyzedPath);
    return state?.functions.find((v) => v.line === fn.line && v.name === fn.name)
      || state?.functions.find((v) => v.name === fn.name) || null;
  }

  async function runVerify(v, leanPath, leanDecl, status) {
    const path = analyzedPath;
    verifying.add(v.key);
    status.textContent = "Lean으로 검사하는 중…";
    status.dataset.kind = "";
    try {
      const res = await api("/api/verifications/verify", { path, function: v.key, leanPath, leanDecl });
      status.textContent = res.message;
      status.dataset.kind = res.verified ? "ok" : "error";
    } catch (err) {
      status.textContent = err.message || String(err);
      status.dataset.kind = "error";
    } finally {
      verifying.delete(v.key);
      await studioHost.refreshVerification(path).catch(() => {});
    }
  }

  function verifyRow(fn) {
    const v = verificationOf(fn);
    if (!v) return null;
    const row = el("div", undefined, "branch-row verify");
    row.dataset.state = v.state;
    const head = el("div", undefined, "branch-head");
    head.append(el("span", "", "branch-line"), el("span", "Lean", "branch-kind lean"),
      badge(verifying.has(v.key) ? ["검사 중…", "muted", "Lean 검사를 기다리는 중"] : VERIFY_STATE[v.state] || VERIFY_STATE.unbound));
    if (v.lean) head.append(el("code", `${v.lean.decl} · ${v.lean.path.split("/").pop()}`, "branch-verify-target"));
    row.append(head);
    const body = el("div", undefined, "branch-detail branch-verify");
    const leanPath = el("input");
    leanPath.placeholder = "Lean 파일 경로 (/…/Proofs.lean)";
    leanPath.value = v.lean?.path || (analyzedPath || "").replace(/\.[^./]+$/, ".lean");
    const leanDecl = el("input");
    leanDecl.placeholder = "정리 이름";
    leanDecl.value = v.lean?.decl || `${fn.name.split(/[.:]+/).pop()}_spec`;
    const status = el("p", v.message || "", "branch-verify-status");
    status.dataset.kind = v.verified ? "ok" : v.state === "unbound" ? "" : "error";
    const go = el("button", v.lean ? "다시 검증" : "연결하고 검증", "branch-run primary");
    go.type = "button";
    go.disabled = verifying.has(v.key);
    go.onclick = (event) => {
      event.stopPropagation();
      if (!leanPath.value.trim() || !leanDecl.value.trim()) return;
      go.disabled = true;
      runVerify(v, leanPath.value.trim(), leanDecl.value.trim(), status);
    };
    body.append(leanPath, leanDecl, go);
    if (v.lean) {
      const open = el("button", "Lean 열기", "branch-run ghost");
      open.type = "button";
      open.onclick = (event) => { event.stopPropagation(); studioHost.openFile(v.lean.path); };
      const unbind = el("button", "연결 해제", "branch-run ghost");
      unbind.type = "button";
      unbind.onclick = async (event) => {
        event.stopPropagation();
        try {
          await api("/api/verifications/unbind", { path: analyzedPath, function: v.key });
        } catch (err) {
          status.textContent = err.message || String(err);
          status.dataset.kind = "error";
        }
        await studioHost.refreshVerification(analyzedPath).catch(() => {});
      };
      body.append(open, unbind);
    }
    for (const node of [leanPath, leanDecl]) node.onclick = (event) => event.stopPropagation();
    row.append(body, status);
    return row;
  }

  function functionCard(fn) {
    const card = el("section", undefined, "branch-fn");
    const head = el("header", undefined, "branch-fn-head");
    const sig = fn.module ? fn.name : `${fn.name}(${fn.params.map((p) => p.type ? `${p.name}: ${p.type}` : p.name).join(", ")})`;
    const title = el("button", sig, "branch-fn-name");
    title.type = "button";
    title.onclick = () => jump(fn.line, "active");
    head.append(title, el("span", `${fn.line}–${fn.endLine}행`, "branch-fn-lines"));
    if (fn.approx) {
      const tag = el("span", "근사 포함", "branch-tag");
      tag.title = "알 수 없는 호출 결과나 반복문 요약이 들어가 '둘 다 가능' 판정 일부는 실제로 불가능할 수 있습니다. '항상 참/거짓·도달 불가'는 그대로 확실합니다.";
      head.append(tag);
    }
    if (fn.truncated) head.append(el("span", "분석 한도 도달", "branch-tag bad"));
    card.append(head);
    if (fn.sideEffects) card.append(effectsRow(fn));
    const verify = verifyRow(fn);
    if (verify) card.append(verify);
    const items = [
      ...fn.branches.map((b) => ({ line: b.line, node: branchRow(b, fn) })),
      ...fn.loops.map((lp) => ({ line: lp.line, node: loopRow(lp, fn) })),
      ...fn.warnings.map((w) => ({ line: w.line, node: warningRow(w, fn) })),
    ].sort((a, b) => a.line - b.line);
    if (!items.length) card.append(el("p", "조건문 · 반복문이 없습니다.", "branch-empty"));
    for (const item of items) card.append(item.node);
    for (const note of fn.notes || []) card.append(el("p", note, "branch-empty"));
    return card;
  }

  function render() {
    const box = $id("viz-branch-body");
    const summary = $id("viz-branch-summary");
    if (!box) return;
    if (!result) {
      box.replaceChildren(el("p", "조건문의 분기 가능성과 반복문의 반복 횟수 · 종료 여부를 Z3 SMT 솔버로 증명합니다. ‘Z3로 분석’을 누르세요.", "branch-empty"));
      summary.replaceChildren();
      $id("viz-branch-model").textContent = "";
      return;
    }
    const s = result.summary;
    const pill = (text, tone, title) => { const n = el("span", text, "branch-pill " + tone); n.title = title; return n; };
    summary.replaceChildren(
      pill(`둘 다 가능 ${s.both}`, "ok", "참 · 거짓 모두 실행 가능한 조건"),
      pill(`항상 참 ${s.always}`, s.always ? "warn" : "muted", "else가 죽은 코드인 조건"),
      pill(`항상 거짓 ${s.never}`, s.never ? "bad" : "muted", "본문이 죽은 코드인 조건"),
      pill(`도달 불가 ${s.unreachable}`, s.unreachable ? "bad" : "muted", "실행이 닿지 않는 조건"),
      pill(`무한 루프 가능 ${s.infinite}`, s.infinite ? "bad" : "muted", "끝나지 않는 입력이 있는 반복문"),
      pill(`경고 ${s.warnings}`, s.warnings ? "warn" : "muted", "0으로 나누기 · 인덱스 범위 · assert 실패가 가능한 곳"),
      pill(`부수 효과 있는 함수 ${s.impure ?? 0}`, s.impure ? "bad" : "muted", "상태 변경 · 입출력 · 난수 · 외부 호출이 있는 함수"),
    );
    if (s.unknown) summary.append(pill(`판정 불가 ${s.unknown}`, "muted", "시간 안에 판정하지 못한 조건"));
    const cards = result.functions.map(functionCard);
    if (!cards.length) cards.push(el("p", "분석할 함수나 조건문을 찾지 못했습니다.", "branch-empty"));
    if (result.skipped?.length) cards.push(el("p", `시간 한도로 건너뛴 함수: ${result.skipped.join(", ")}`, "branch-empty"));
    box.replaceChildren(...cards);
    $id("viz-branch-model").textContent = `${result.languageName} · Z3 ${result.solver.version} · ${result.model}`;
  }

  function tick() {
    if (!visible || busy || !$id("viz-branch-auto")?.checked) return;
    const file = currentFile();
    if (!file || !file.language || file.text === null) return;
    if (file.path !== analyzedPath || file.text !== analyzedText) analyze();
  }

  function shown() {
    visible = true;
    clearInterval(timer);
    timer = setInterval(tick, 1500);
    analyze();
  }

  function hidden() {
    visible = false;
    clearInterval(timer);
    timer = null;
  }

  window.addEventListener("qnb:verification-status", (event) => {
    if (!visible || !result || event.detail?.path !== analyzedPath) return;
    // keep what the user is typing in a binding form
    if (document.activeElement?.closest?.(".branch-verify")) return;
    render();
  });

  function init() {
    if (!$id("viz-branch-run")) return;
    $id("viz-branch-run").onclick = () => analyze(true);
    render();
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();

  return { analyze, shown, hidden, get result() { return result; } };
})();
