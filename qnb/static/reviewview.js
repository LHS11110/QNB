"use strict";

window.QNBReview = (() => {
  const get = id => document.getElementById(id);
  const label = { queued: "배정 대기", running: "에이전트 작업 중", review: "검토 대기", approved: "승인됨",
    unrated: "이해 미확인", learning: "학습 중", understood: "이해함" };
  const node = (tag, text) => Object.assign(document.createElement(tag), { textContent: text });
  let generation = 0;

  async function handle(fn) {
    try {
      get("review-message").textContent = "";
      await fn();
    } catch (err) {
      get("review-message").textContent = err.message;
    }
  }

  function button(text, fn) {
    const b = node("button", text);
    b.type = "button";
    b.onclick = () => handle(async () => {
      b.disabled = true;
      try { await fn(); } finally { b.disabled = false; }
    });
    return b;
  }

  async function update(args) {
    await api("reviews", args);
    await refresh();
  }

  function comparison(report) {
    if (!report.comparison) return node("pre", report.diff);
    const { before, after, groups } = report.comparison;
    const wrap = node("div", "");
    wrap.className = "review-comparison";
    const table = document.createElement("table");
    const header = table.createTHead().insertRow();
    for (const title of ["등록 시점", "제출 시점"]) header.append(node("th", title));
    const body = table.createTBody();
    for (const [kind, a, b, c, d] of groups) {
      const row = body.insertRow();
      for (const [lines, start, end, tone] of [[before, a, b, "removed"], [after, c, d, "added"]]) {
        const cell = row.insertCell();
        if (kind !== "equal" && end > start) cell.className = tone;
        const content = lines.slice(start, end).map((line, i) =>
          String(start + i + 1) + "  " + line.replace(/[\r\n]+$/, "")).join("\n");
        cell.append(node("pre", content));
      }
    }
    wrap.append(table);
    return wrap;
  }

  async function changedTree() {
    const container = get("review-tree-body");
    const target = folder;
    const data = await vmRequest("git", { operation: "status", path: target });
    const names = { added: "추가", untracked: "미추적", deleted: "삭제", modified: "수정", staged: "스테이징",
      renamed: "이름 변경", conflict: "충돌" };
    const root = node("ul", "");
    const dirs = new Map([[target, root]]);
    function directory(path) {
      if (dirs.has(path)) return dirs.get(path);
      const split = path.lastIndexOf("/");
      const parent = directory(path.slice(0, split) || "/");
      const item = node("li", path.slice(split + 1) + "/");
      const children = node("ul", "");
      item.append(children);
      parent.append(item);
      dirs.set(path, children);
      return children;
    }
    for (const [path, kind, isDir] of data.files || []) {
      if (!names[kind] || !path.startsWith(target === "/" ? "/" : target + "/")) continue;
      const split = path.lastIndexOf("/");
      directory(path.slice(0, split) || "/").append(node("li",
        path.slice(split + 1) + (isDir ? "/" : "") + " · " + names[kind]));
    }
    container.replaceChildren(node("strong", target), root);
    if (!root.children.length) container.append(node("p", data.repo ? "변경된 파일이 없습니다." : "이 폴더에 Git 저장소가 없습니다."));
    if (data.truncated) container.append(node("p", "변경 목록의 일부만 표시합니다."));
  }

  async function details(task, area) {
    const report = await api("reviews", { action: "detail", id: task.id });
    area.replaceChildren(node("p", report.semantic),
      node("p", "검토 근거 · " + (report.reasons.join(" · ") || "추가 위험 신호 없음")),
      node("p", "지정 정리 · " + report.proof.state + " " + (report.proof.message || "")));
    for (const symbol of report.symbols) area.append(node("div", symbol.change + " · " + symbol.name));
    for (const op of report.behavior) area.append(node("div",
      `${op.kind} ${op.delta > 0 ? "추가" : "삭제"} ×${Math.abs(op.delta)} · ${op.expression}`));
    area.append(comparison(report));
    if (report.history.length) {
      const history = node("details", "");
      history.append(node("summary", "검토 기록"));
      for (const event of report.history) {
        const what = event.action === "rework" ? "재작업 · " + event.value :
          event.action === "approve" ? "승인" : label[event.value];
        history.append(node("p", new Date(event.recorded * 1000).toLocaleString() + " · " + what));
      }
      area.append(history);
    }
    if (runLanguage(task.path)) {
      area.append(button("현재 파일 실행·시각화", async () => {
        await studioHost.openFile(task.path);
        await studioHost.runPlainFile(task.path);
      }));
    }
    if (task.state !== "review") return;
    const act = (action, extra = {}) => update({ action, id: task.id, revision: task.revision, ...extra });
    area.append(button("더 학습하기", () => act("understanding", { value: "learning" })),
      button("이해함", () => act("understanding", { value: "understood" })));
    const feedback = document.createElement("textarea");
    feedback.placeholder = "에이전트에게 전달할 재작업 사유";
    feedback.maxLength = 2000;
    area.append(feedback, button("재작업 요청", () => act("rework", { feedback: feedback.value })));
    const approve = button("이 변경 승인", () => act("approve"));
    approve.disabled = task.understanding !== "understood" || report.proof.state === "실패";
    area.append(approve);
  }

  async function refresh() {
    const current = ++generation;
    const board = await api("reviews");
    if (current !== generation) return;
    get("review-capacity").value = board.capacity;
    const list = get("review-list");
    list.replaceChildren();
    board.tasks.sort((a, b) => Number(b.state === "review") - Number(a.state === "review") || b.risk - a.risk || b.id - a.id);
    for (const task of board.tasks) {
      const card = document.createElement("article");
      card.append(node("strong", task.requirement), node("p", task.path + " · " + label[task.state]));
      if (task.steps?.length) {
        const steps = document.createElement("ol");
        let found = false;
        for (const step of task.steps) {
          const current = !found && step.result === null;
          if (current) found = true;
          const status = step.result !== null ? "완료" : current && task.state === "running" ? "진행 중" : "대기";
          const item = node("li", step.instruction + " · " + status);
          if (step.result !== null) item.append(node("p", step.result));
          steps.append(item);
        }
        card.append(steps);
      }
      if (task.feedback) card.append(node("p", "재작업 사유 · " + task.feedback));
      if (["review", "approved"].includes(task.state)) {
        card.append(node("p", label[task.understanding] + " · 위험 신호 " + task.risk + "개"));
        const area = document.createElement("div");
        card.append(button("검증 결과와 변경 보기", () => details(task, area)), area);
      }
      list.append(card);
    }
    if (!board.tasks.length) list.textContent = "등록된 작업이 없습니다.";
  }

  function show() {
    const form = get("review-create");
    if (!form.elements.path.value) form.elements.path.value = active || "";
    form.onsubmit = event => {
      event.preventDefault();
      handle(async () => {
        const submit = form.querySelector("button");
        submit.disabled = true;
        try {
          const fields = Object.fromEntries(new FormData(form));
          const steps = fields.steps.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
          await api("reviews", { action: "create", ...fields, steps });
          form.reset();
          await refresh();
        } finally { submit.disabled = false; }
      });
    };
    get("review-plan").onclick = () => {
      if (!form.elements.requirement.reportValidity()) return;
      const requirements = form.elements.requirement.value.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
      if (form.elements.steps.value.trim()) { form.elements.steps.focus(); return; }
      form.elements.steps.value = ["대상 파일에서 현재 동작과 변경 위치를 확인한다.",
        ...requirements, "변경 결과를 실행하거나 검증하고 확인한 내용을 기록한다."].join("\n");
    };
    get("review-tree-body").replaceChildren();
    get("review-tree").onclick = () => handle(changedTree);
    get("review-capacity").onchange = event => handle(() => update({ action: "capacity", capacity: Number(event.target.value) }));
    get("review-refresh").onclick = () => handle(refresh);
    handle(refresh);
  }
  return { show };
})();
