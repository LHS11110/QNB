"use strict";

window.QNBVerification = (() => {
  let currentPath;
  const $id = (id) => document.getElementById(id);
  const el = (tag, text, cls) => {
    const node = document.createElement(tag);
    if (text !== undefined && text !== null) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  };

  function badge([label, tone, title]) {
    const node = el("span", label, "verification-badge " + tone);
    node.title = title;
    return node;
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

  async function runVerify(path, v, leanPath, leanDecl, status) {
    verifying.add(v.key);
    status.textContent = "Lean으로 검사하는 중…";
    status.dataset.kind = "";
    try {
      const res = await api("verifications/verify", { path, function: v.key, leanPath, leanDecl });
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

  function verifyRow(v, path) {
    const row = el("div", undefined, "verification-row verify");
    row.dataset.state = v.state;
    const head = el("div", undefined, "verification-head");
    head.append(el("button", v.key, "verification-name"), el("span", "Lean", "verification-kind lean"),
      badge(verifying.has(v.key) ? ["검사 중…", "muted", "Lean 검사를 기다리는 중"] : VERIFY_STATE[v.state] || VERIFY_STATE.unbound));
    if (v.lean) head.append(el("code", `${v.lean.decl} · ${v.lean.path.split("/").pop()}`, "verification-verify-target"));
    head.firstChild.onclick = () => studioHost.highlightLine(path, null, v.line, "active", true);
    row.append(head);
    const body = el("div", undefined, "verification-detail verification-verify");
    const leanPath = el("input");
    leanPath.placeholder = "Lean 파일 경로 (/…/Proofs.lean)";
    leanPath.value = v.lean?.path || (path || "").replace(/\.[^./]+$/, ".lean");
    const leanDecl = el("input");
    leanDecl.placeholder = "정리 이름";
    leanDecl.value = v.lean?.decl || `${v.name.split(/[.:]+/).pop()}_spec`;
    const status = el("p", v.message || "", "verification-verify-status");
    status.dataset.kind = v.verified ? "ok" : v.state === "unbound" ? "" : "error";
    const go = el("button", v.lean ? "다시 검증" : "연결하고 검증", "verification-run primary");
    go.type = "button";
    go.disabled = verifying.has(v.key);
    go.onclick = (event) => {
      event.stopPropagation();
      if (!leanPath.value.trim() || !leanDecl.value.trim()) return;
      go.disabled = true;
      runVerify(path, v, leanPath.value.trim(), leanDecl.value.trim(), status);
    };
    body.append(leanPath, leanDecl, go);
    if (v.lean) {
      const open = el("button", "Lean 열기", "verification-run ghost");
      open.type = "button";
      open.onclick = (event) => { event.stopPropagation(); studioHost.openFile(v.lean.path); };
      const unbind = el("button", "연결 해제", "verification-run ghost");
      unbind.type = "button";
      unbind.onclick = async (event) => {
        event.stopPropagation();
        try {
          await api("verifications/unbind", { path: path, function: v.key });
        } catch (err) {
          status.textContent = err.message || String(err);
          status.dataset.kind = "error";
        }
        await studioHost.refreshVerification(path).catch(() => {});
      };
      body.append(open, unbind);
    }
    for (const node of [leanPath, leanDecl]) node.onclick = (event) => event.stopPropagation();
    row.append(body, status);
    return row;
  }

  function render() {
    const body = $id("verification-body");
    const functions = studioHost.verificationFor(currentPath)?.functions || [];
    body.replaceChildren(...functions.map(fn => verifyRow(fn, currentPath)));
    if (!functions.length) body.textContent = "검증할 함수가 없습니다.";
  }

  function show() {
    currentPath = active;
    render();
    if (VERIFIABLE.test(currentPath || "")) {
      const path = currentPath;
      studioHost.refreshVerification(path).catch(err => {
        if (path === currentPath) $id("verification-body").textContent = err.message;
      });
    }
  }

  function activeFileChanged() {
    if (!$id("viz-pane-verification")?.hidden && currentPath !== active) show();
  }

  window.addEventListener("qnb:verification-status", event => {
    if (!$id("viz-pane-verification").hidden && event.detail.path === currentPath &&
        !document.activeElement?.closest(".verification-verify input")) render();
  });

  return { show, activeFileChanged };
})();
