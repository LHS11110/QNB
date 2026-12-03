"use strict";

/* Left panel views beside the explorer: workspace search and source control (Git).
 * Uses app.js globals ($, element, button, vmRequest, openFile, openCodeLocation, folder, status). */
window.QNBSidePanel = (() => {
  const PANES = ["explorer", "search", "git"];
  let pane = "explorer";

  function show(name, { focus = true } = {}) {
    if (!PANES.includes(name)) return;
    pane = name;
    for (const id of PANES) {
      const tab = $("side-tab-" + id);
      tab.setAttribute("aria-selected", String(id === name));
      tab.classList.toggle("active", id === name);
      $("side-pane-" + id).hidden = id !== name;
    }
    if ($("ide").classList.contains("sidebar-collapsed")) $("sidebar-toggle").click();
    if (name === "search") {
      search.restore();
      if (focus) requestAnimationFrame(() => $("side-search-input").focus());
    }
    if (name === "git") git.open();
  }

  function refreshExplorer() {
    if (typeof showFolder === "function") showFolder(folder);
  }

  function relTime(seconds) {
    const diff = Math.max(0, Date.now() / 1000 - seconds);
    if (diff < 60) return "방금";
    if (diff < 3600) return Math.floor(diff / 60) + "분 전";
    if (diff < 86400) return Math.floor(diff / 3600) + "시간 전";
    if (diff < 86400 * 30) return Math.floor(diff / 86400) + "일 전";
    return new Date(seconds * 1000).toLocaleDateString();
  }

  function fileLabel(path) {
    const node = element("span", "", "sp-file");
    const icon = window.QNBFileIcons ? QNBFileIcons.create(path, "file") : null;
    if (icon) { icon.classList?.add("sp-file-icon"); node.append(icon); }
    node.append(element("span", basename(path), "sp-file-name"));
    const dir = dirname(path);
    if (dir !== "/") node.append(element("span", dir.slice(1), "sp-file-dir"));
    return node;
  }

  /* ============================== SEARCH ============================== */
  const search = (() => {
    const opts = { mode: "content", caseSensitive: false, wholeWord: false, regex: false };
    let timer = null;
    let seq = 0;
    let lastKey = "";
    const collapsed = new Set();

    function params() {
      const query = $("side-search-input").value;
      return {
        mode: opts.mode, query,
        folder: $("side-search-folder").checked ? folder : "/",
        caseSensitive: opts.caseSensitive, wholeWord: opts.wholeWord, regex: opts.regex,
        include: opts.mode === "content" ? $("side-search-include").value.trim() : "",
      };
    }

    function setStatus(text, error = false) {
      const node = $("side-search-status");
      node.textContent = text;
      node.classList.toggle("error", error);
    }

    function schedule(delay = 450) {
      clearTimeout(timer);
      timer = setTimeout(run, delay);
    }

    async function run(force = false) {
      clearTimeout(timer);
      const request = params();
      const key = JSON.stringify(request);
      if (!request.query.trim()) {
        seq++;
        lastKey = "";
        $("side-search-results").replaceChildren();
        setStatus("");
        return;
      }
      if (key === lastKey && !force) return;
      lastKey = key;
      const current = ++seq;
      setStatus("검색 중…");
      try {
        const result = await vmRequest("search", request);
        if (current !== seq) return;
        render(result);
      } catch (error) {
        if (current !== seq) return;
        lastKey = "";
        $("side-search-results").replaceChildren();
        setStatus(error.message, true);
      }
    }

    function highlight(text, col, length) {
      const node = element("span", "", "sp-match-text");
      // show some context before the match on long lines
      let start = 0;
      if (col > 40) start = col - 30;
      const prefix = start ? "…" : "";
      if (!length) {
        node.textContent = prefix + text.slice(start).trimEnd();
        return node;
      }
      node.append(document.createTextNode(prefix + text.slice(start, col).replace(/^\s+/, "")));
      node.append(element("mark", text.slice(col, col + length)));
      node.append(document.createTextNode(text.slice(col + length)));
      return node;
    }

    function render(result) {
      const host = $("side-search-results");
      if (result.mode === "files") {
        const rows = result.files.map((path) => {
          const row = button("", () => openFile(path), "sp-row sp-file-row", path);
          row.append(fileLabel(path));
          return row;
        });
        host.replaceChildren(...rows);
        setStatus(result.files.length ? `파일 ${result.files.length}개${result.more ? "+ (일부만 표시)" : ""}` : "일치하는 파일이 없습니다.");
        return;
      }
      const groups = [];
      for (const file of result.results) {
        const group = element("div", "", "sp-group");
        const head = button("", () => {
          if (collapsed.has(file.path)) collapsed.delete(file.path); else collapsed.add(file.path);
          group.classList.toggle("collapsed", collapsed.has(file.path));
        }, "sp-group-head", file.path);
        head.append(element("span", "", "sp-caret"), fileLabel(file.path), element("span", String(file.matches.length), "sp-count"));
        const list = element("div", "", "sp-group-body");
        for (const m of file.matches) {
          const row = button("", () => openCodeLocation(file.path, m.line, m.col, m.length), "sp-row sp-match-row",
            `${file.path}:${m.line}`);
          row.append(element("span", String(m.line), "sp-line-no"), highlight(m.text, m.col, m.length));
          list.append(row);
        }
        group.append(head, list);
        group.classList.toggle("collapsed", collapsed.has(file.path));
        groups.push(group);
      }
      host.replaceChildren(...groups);
      setStatus(result.matchCount
        ? `파일 ${result.results.length}개에서 ${result.matchCount}건${result.more ? "+ (일부만 표시)" : ""} · 저장된 내용 기준`
        : "일치하는 결과가 없습니다.");
    }

    function toggle(id, key) {
      const node = $(id);
      node.addEventListener("click", () => {
        opts[key] = !opts[key];
        node.setAttribute("aria-pressed", String(opts[key]));
        run();
      });
    }

    function init() {
      $("side-search-input").addEventListener("input", () => schedule());
      $("side-search-input").addEventListener("keydown", (event) => {
        if (event.key === "Enter") { event.preventDefault(); run(true); }
        if (event.key === "Escape") { $("side-search-input").value = ""; run(); }
      });
      $("side-search-include").addEventListener("input", () => schedule());
      $("side-search-include").addEventListener("keydown", (event) => { if (event.key === "Enter") run(true); });
      $("side-search-folder").addEventListener("change", () => run());
      $("side-search-refresh").addEventListener("click", () => run(true));
      $("side-search-collapse").addEventListener("click", () => {
        const groups = [...document.querySelectorAll("#side-search-results .sp-group")];
        const collapse = groups.some((g) => !g.classList.contains("collapsed"));
        for (const g of groups) {
          g.classList.toggle("collapsed", collapse);
          const path = g.querySelector(".sp-group-head")?.title;
          if (path) { if (collapse) collapsed.add(path); else collapsed.delete(path); }
        }
      });
      for (const node of document.querySelectorAll("#side-search-mode button")) {
        node.addEventListener("click", () => {
          opts.mode = node.dataset.mode;
          for (const other of document.querySelectorAll("#side-search-mode button")) {
            other.setAttribute("aria-pressed", String(other === node));
          }
          $("side-pane-search").dataset.mode = opts.mode;
          $("side-search-input").placeholder = opts.mode === "files" ? "파일 이름 검색" : "파일 내용 검색";
          run();
        });
      }
      toggle("side-search-case", "caseSensitive");
      toggle("side-search-word", "wholeWord");
      toggle("side-search-regex", "regex");
    }

    /* Ctrl+Shift+F with text selected in the editor searches for it. */
    function restore() {
      const selected = window.getSelection?.()?.toString() || "";
      if (selected && !selected.includes("\n") && selected.length <= 200) {
        $("side-search-input").value = selected;
        run(true);
      }
    }

    return { init, run, restore };
  })();

  /* ============================== GIT ============================== */
  const git = (() => {
    let repo = null;
    let repos = [];
    let state = null;
    let busy = false;
    let pollTimer = null;
    let logSkip = 0;
    const LETTERS = { M: "M", A: "A", D: "D", R: "R", C: "C", T: "T", "?": "U" };
    const CODE_LABEL = {
      M: "수정됨", A: "추가됨", D: "삭제됨", R: "이름 변경됨", C: "복사됨", T: "형식 변경됨", "?": "추적되지 않음",
      UU: "양쪽 수정 충돌", AA: "양쪽 추가 충돌", DD: "양쪽 삭제 충돌", AU: "충돌 (우리가 추가)", UA: "충돌 (그쪽이 추가)",
      DU: "충돌 (우리가 삭제)", UD: "충돌 (그쪽이 삭제)",
    };

    function setStatus(text, error = false) {
      const node = $("git-panel-status");
      node.textContent = text || "";
      node.hidden = !text;
      node.classList.toggle("error", error);
    }

    async function call(operation, payload = {}) {
      return vmRequest("git", { operation, repo, ...payload });
    }

    /* Run a state-changing operation, show its result and refresh everything that depends on Git. */
    async function act(label, operation, payload = {}, { reload = true } = {}) {
      if (busy) return null;
      busy = true;
      document.getElementById("side-pane-git").classList.add("busy");
      setStatus(label + "…");
      try {
        const result = await call(operation, payload);
        if (result && Array.isArray(result.staged)) render(result);
        setStatus("");
        window.QNBGit?.refresh(0);
        if (reload) loadLog(true);
        return result;
      } catch (error) {
        setStatus(error.message, true);
        return null;
      } finally {
        busy = false;
        document.getElementById("side-pane-git").classList.remove("busy");
      }
    }

    async function loadRepos() {
      try {
        repos = (await vmRequest("git", { operation: "repos" })).repos || [];
      } catch (error) {
        repos = [];
        setStatus(error.message, true);
      }
      // prefer the repository the explorer is currently inside
      const explorerRepo = window.QNBGit?.state?.repo;
      if (!repo || !repos.includes(repo)) {
        repo = (typeof explorerRepo === "string" && repos.includes(explorerRepo)) ? explorerRepo
          : repos.find((r) => folder === r || folder.startsWith(r === "/" ? "/" : r + "/") ) || repos[0] || null;
      }
      const select = $("git-repo-select");
      select.replaceChildren(...repos.map((r) => {
        const option = element("option", "/workspace" + (r === "/" ? "" : r));
        option.value = r;
        option.selected = r === repo;
        return option;
      }));
      $("git-repo-row").hidden = repos.length < 2;
    }

    async function refresh({ quiet = false } = {}) {
      if (busy) return;
      if (!repo) {
        renderEmpty();
        return;
      }
      try {
        render(await call("panel"));
        if (!quiet) setStatus("");
      } catch (error) {
        if (error.status === 404) { repo = null; await loadRepos(); if (!repo) renderEmpty(); else refresh(); return; }
        if (!quiet) setStatus(error.message, true);
      }
    }

    async function open() {
      $("git-empty").hidden = true;
      await loadRepos();
      if (!repo) { renderEmpty(); return; }
      await refresh();
      loadLog(true);
      startPolling();
    }

    function startPolling() {
      clearInterval(pollTimer);
      pollTimer = setInterval(() => {
        if (pane === "git" && !document.hidden && !$("ide").classList.contains("sidebar-collapsed")) refresh({ quiet: true });
        else if (pane !== "git") clearInterval(pollTimer);
      }, 20000);
    }

    function renderEmpty() {
      state = null;
      $("git-main").hidden = true;
      $("git-empty").hidden = false;
      $("git-empty-folder").textContent = "/workspace" + (folder === "/" ? "" : folder);
      updateBadge(0);
    }

    function updateBadge(count) {
      const badge = $("side-git-count");
      badge.hidden = !count;
      badge.textContent = count > 99 ? "99+" : String(count);
    }

    function changeRow(entry, kind) {
      const row = element("div", "", "sp-row git-row");
      row.title = `${entry.path}\n${CODE_LABEL[entry.code] || entry.code}${entry.from ? `\n이전 이름: ${entry.from}` : ""}`;
      const main = button("", () => openDiff(entry, kind), "git-row-main");
      main.append(fileLabel(entry.path));
      const code = kind === "conflict" ? "!" : LETTERS[entry.code] || entry.code;
      const letter = element("span", code, "git-letter git-code-" + (kind === "conflict" ? "conflict" : (entry.code === "?" ? "untracked" : entry.code)));
      const actions = element("span", "", "git-row-actions");
      const deleted = entry.code === "D";
      if (!deleted) actions.append(button("", () => openFile(entry.path), "git-act git-act-open", "파일 열기"));
      if (kind === "changed" || kind === "untracked") {
        actions.append(button("", () => discard([entry], kind === "untracked"), "git-act git-act-discard",
          kind === "untracked" ? "파일 삭제" : "변경 되돌리기"));
      }
      if (kind === "staged") actions.append(button("", () => act("스테이징 취소", "unstage", { paths: [entry.path] }, { reload: false }), "git-act git-act-unstage", "스테이징 취소"));
      else actions.append(button("", () => act("스테이징", "stage", { paths: [entry.path] }, { reload: false }), "git-act git-act-stage", kind === "conflict" ? "충돌 해결됨으로 표시 (스테이징)" : "스테이징"));
      row.append(main, actions, letter);
      return row;
    }

    function section(title, entries, kind, headActions) {
      if (!entries.length) return null;
      const box = element("div", "", "git-section git-section-" + kind);
      const head = element("div", "", "git-section-head");
      const toggleBtn = button("", () => box.classList.toggle("collapsed"), "git-section-toggle");
      toggleBtn.append(element("span", "", "sp-caret"), element("span", title), element("span", String(entries.length), "sp-count"));
      const actions = element("span", "", "git-row-actions");
      for (const action of headActions) actions.append(action);
      head.append(toggleBtn, actions);
      const body = element("div", "", "git-section-body");
      body.append(...entries.map((entry) => changeRow(entry, kind)));
      box.append(head, body);
      return box;
    }

    function render(result) {
      state = result;
      $("git-empty").hidden = true;
      $("git-main").hidden = false;
      const branch = result.detached ? `HEAD (${result.head?.short || "분리됨"})` : (result.branch || "HEAD");
      $("git-branch-name").textContent = branch;
      $("git-branch-btn").title = "브랜치 바꾸기 · 만들기" + (result.upstream ? `\n업스트림: ${result.upstream}` : "\n업스트림 없음");
      const sync = [];
      if (result.ahead) sync.push(`↑${result.ahead}`);
      if (result.behind) sync.push(`↓${result.behind}`);
      $("git-sync-state").textContent = sync.join(" ") || (result.upstream ? "동기화됨" : "");
      $("git-sync-state").title = result.upstream ? `${result.upstream} 대비 보낼 커밋 ${result.ahead}개, 받을 커밋 ${result.behind}개` : "";
      $("git-push").title = result.upstream ? `푸시 (${result.upstream})` : "브랜치 게시 (origin에 푸시하고 업스트림 설정)";
      const merging = result.merging ? element("div", "병합 진행 중: 충돌을 해결하고 스테이징한 뒤 커밋하세요.", "git-merge-note") : null;
      const sections = [
        section("병합 충돌", result.conflicts, "conflict", []),
        section("스테이징된 변경", result.staged, "staged", [
          button("", () => act("모두 스테이징 취소", "unstage", {}, { reload: false }), "git-act git-act-unstage", "모두 스테이징 취소"),
        ]),
        section("변경", result.changed, "changed", [
          button("", () => discard(result.changed, false), "git-act git-act-discard", "모든 변경 되돌리기"),
          button("", () => act("모두 스테이징", "stage", { paths: result.changed.map((e) => e.path) }, { reload: false }), "git-act git-act-stage", "모두 스테이징"),
        ]),
        section("추적되지 않는 파일", result.untracked, "untracked", [
          button("", () => act("모두 스테이징", "stage", { paths: result.untracked.map((e) => e.path) }, { reload: false }), "git-act git-act-stage", "모두 스테이징"),
        ]),
      ].filter(Boolean);
      const total = new Set([...result.conflicts, ...result.staged, ...result.changed, ...result.untracked].map((e) => e.path)).size;
      if (!sections.length) sections.push(element("p", result.head ? "작업 트리가 깨끗합니다. 커밋할 변경이 없습니다." : "아직 커밋이 없습니다. 파일을 만들고 스테이징한 뒤 첫 커밋을 하세요.", "git-clean"));
      if (result.truncated) sections.push(element("p", "변경된 파일이 너무 많아 일부만 표시합니다.", "git-clean"));
      $("git-changes").replaceChildren(...[merging, ...sections].filter(Boolean));
      const stagedCount = result.staged.length;
      $("git-commit").textContent = stagedCount ? `✓ 커밋 (${stagedCount})` : (total ? "✓ 모두 커밋" : "✓ 커밋");
      $("git-commit").title = stagedCount ? "스테이징된 변경을 커밋합니다 (Ctrl+Enter)" : "변경을 모두 스테이징하고 커밋합니다 (Ctrl+Enter)";
      $("git-amend").disabled = !result.head;
      updateBadge(total);
    }

    async function discard(entries, untracked) {
      if (!entries.length) return;
      const names = entries.slice(0, 5).map((e) => basename(e.path)).join(", ") + (entries.length > 5 ? ` 외 ${entries.length - 5}개` : "");
      const question = untracked
        ? `추적되지 않는 파일을 삭제할까요? 되돌릴 수 없습니다.\n${names}`
        : `변경 내용을 버리고 마지막으로 스테이징(또는 커밋)한 상태로 되돌릴까요? 되돌릴 수 없습니다.\n${names}`;
      if (!window.confirm(question)) return;
      await act(untracked ? "파일 삭제" : "변경 되돌리기", "discard", { paths: entries.map((e) => e.path), untracked }, { reload: false });
      refreshExplorer();
    }

    async function commit() {
      if (!state) return;
      const message = $("git-commit-message").value;
      const amend = $("git-amend").checked;
      const total = state.changed.length + state.untracked.length + state.conflicts.length;
      let stageAll = false;
      if (!state.staged.length && !amend) {
        if (!total) { setStatus("커밋할 변경이 없습니다.", true); return; }
        if (!window.confirm("스테이징된 변경이 없습니다. 모든 변경을 스테이징하고 커밋할까요?")) return;
        stageAll = true;
      }
      if (!message.trim() && !amend) {
        setStatus("커밋 메시지를 입력하세요.", true);
        $("git-commit-message").focus();
        return;
      }
      const result = await act(amend ? "마지막 커밋 수정" : "커밋", "commit", { message, amend, stageAll });
      if (result) {
        $("git-commit-message").value = "";
        $("git-amend").checked = false;
        setStatus(result.committed ? "커밋했습니다: " + result.committed : "커밋했습니다.");
      }
    }

    async function loadLog(reset = false) {
      if (!repo) return;
      if (reset) logSkip = 0;
      try {
        const result = await call("log", { skip: logSkip, limit: 30 });
        const host = $("git-log");
        const rows = result.commits.map((c) => {
          const row = button("", () => openCommit(c.sha), "sp-row git-commit-row", `${c.sha}\n${c.author} <${c.email}>\n${new Date(c.time * 1000).toLocaleString()}`);
          const refs = c.refs.slice(0, 2).map((r) => element("span", r.replace("HEAD -> ", ""), "git-ref"));
          row.append(element("span", c.subject || "(메시지 없음)", "git-commit-subject"), ...refs,
            element("span", `${c.author} · ${relTime(c.time)}`, "git-commit-meta"));
          return row;
        });
        if (reset) host.replaceChildren(...rows); else host.append(...rows);
        if (reset && !rows.length) host.replaceChildren(element("p", "아직 커밋이 없습니다.", "git-clean"));
        logSkip += result.commits.length;
        $("git-log-more").hidden = !result.more;
      } catch (error) {
        if (reset) $("git-log").replaceChildren(element("p", error.message, "git-clean"));
      }
    }

    /* ---------- diff / commit viewer ---------- */
    function diffLines(text) {
      const pre = element("pre", "", "git-diff");
      const lines = text.split("\n");
      for (const line of lines) {
        let cls = "";
        if (line.startsWith("+++") || line.startsWith("---") || line.startsWith("diff ") || line.startsWith("index ")) cls = "meta";
        else if (line.startsWith("@@")) cls = "hunk";
        else if (line.startsWith("+")) cls = "add";
        else if (line.startsWith("-")) cls = "del";
        pre.append(element("span", line + "\n", cls ? "d-" + cls : undefined));
      }
      return pre;
    }

    function openViewer(title, nodes) {
      $("git-viewer-title").textContent = title;
      $("git-viewer-body").replaceChildren(...nodes);
      const dialog = $("git-viewer");
      if (!dialog.open) dialog.showModal();
    }

    async function openDiff(entry, kind) {
      try {
        const result = await call("diff", { path: entry.path, staged: kind === "staged", untracked: kind === "untracked" });
        const actions = element("div", "", "git-viewer-actions");
        if (entry.code !== "D") actions.append(button("파일 열기", () => { $("git-viewer").close(); openFile(entry.path); }, "quiet"));
        const label = kind === "staged" ? "스테이징된 변경" : kind === "untracked" ? "새 파일" : kind === "conflict" ? "충돌" : "작업 트리 변경";
        const nodes = [actions];
        nodes.push(result.diff.trim() ? diffLines(result.diff) : element("p", "표시할 텍스트 변경이 없습니다 (바이너리 파일이거나 권한만 바뀌었을 수 있습니다).", "git-clean"));
        if (result.truncated) nodes.push(element("p", "변경이 커서 앞부분만 표시합니다.", "git-clean"));
        openViewer(`${basename(entry.path)} · ${label}`, nodes);
      } catch (error) {
        setStatus(error.message, true);
      }
    }

    async function openCommit(sha) {
      try {
        const c = await call("show", { sha });
        const head = element("div", "", "git-commit-head");
        head.append(element("pre", c.message, "git-commit-message-full"),
          element("div", `${c.author} <${c.email}> · ${new Date(c.time * 1000).toLocaleString()} · ${c.sha.slice(0, 12)}`, "git-commit-meta"));
        const files = element("div", "", "git-commit-files");
        for (const f of c.files) {
          const row = button("", () => { if (f.code !== "D") { $("git-viewer").close(); openFile(f.path); } }, "sp-row git-row-main", f.path);
          row.append(element("span", f.code, "git-letter git-code-" + f.code), fileLabel(f.path));
          files.append(row);
        }
        const nodes = [head, files, diffLines(c.patch)];
        if (c.truncated) nodes.push(element("p", "변경이 커서 앞부분만 표시합니다.", "git-clean"));
        openViewer(c.message.split("\n")[0] || c.sha.slice(0, 12), nodes);
      } catch (error) {
        setStatus(error.message, true);
      }
    }

    async function openBranches() {
      try {
        const result = await call("branches");
        const list = element("div", "", "git-branch-list");
        for (const name of result.branches) {
          const row = button("", async () => {
            if (name === result.current) return;
            $("git-viewer").close();
            await act(`'${name}' 브랜치로 전환`, "checkout", { branch: name });
            refreshExplorer();
          }, "sp-row git-branch-item" + (name === result.current ? " current" : ""), name);
          row.append(element("span", name === result.current ? "●" : "", "git-branch-dot"), element("span", name));
          list.append(row);
        }
        const form = element("form", "", "git-branch-form");
        const input = element("input");
        input.placeholder = "새 브랜치 이름";
        input.maxLength = 200;
        input.setAttribute("aria-label", "새 브랜치 이름");
        const create = element("button", "만들고 전환", "primary");
        create.type = "submit";
        form.append(input, create);
        form.addEventListener("submit", async (event) => {
          event.preventDefault();
          if (!input.value.trim()) return;
          $("git-viewer").close();
          await act("브랜치 만들기", "checkout", { branch: input.value.trim(), create: true });
        });
        const nodes = [form];
        nodes.push(result.branches.length ? list : element("p", "아직 커밋이 없어서 브랜치가 없습니다.", "git-clean"));
        openViewer("브랜치", nodes);
        requestAnimationFrame(() => input.focus());
      } catch (error) {
        setStatus(error.message, true);
      }
    }

    async function sync(operation) {
      const labels = { fetch: "가져오는 중", pull: "끌어오는 중", push: "푸시하는 중" };
      const result = await act(labels[operation], operation);
      if (result) {
        setStatus(result.output ? result.output.split("\n").slice(-2).join(" ") : "완료했습니다.");
        if (operation === "pull") refreshExplorer();
      }
    }

    function init() {
      $("git-repo-select").addEventListener("change", (event) => { repo = event.target.value; refresh(); loadLog(true); });
      $("git-panel-refresh").addEventListener("click", async () => { await loadRepos(); refresh(); loadLog(true); });
      $("git-commit").addEventListener("click", commit);
      $("git-commit-message").addEventListener("keydown", (event) => {
        if ((event.ctrlKey || event.metaKey) && event.key === "Enter") { event.preventDefault(); commit(); }
      });
      $("git-branch-btn").addEventListener("click", openBranches);
      $("git-fetch").addEventListener("click", () => sync("fetch"));
      $("git-pull").addEventListener("click", () => sync("pull"));
      $("git-push").addEventListener("click", () => sync("push"));
      $("git-log-more").addEventListener("click", () => loadLog(false));
      $("git-viewer-close").addEventListener("click", () => $("git-viewer").close());
      $("git-init").addEventListener("click", async () => {
        if (busy) return;
        busy = true;
        try {
          const result = await vmRequest("git", { operation: "init", path: folder });
          repo = result.repo;
          busy = false;
          await loadRepos();
          render(result);
          loadLog(true);
          window.QNBGit?.refresh(0);
          setStatus("저장소를 만들었습니다.");
        } catch (error) {
          $("git-empty-error").textContent = error.message;
        } finally {
          busy = false;
        }
      });
    }

    return { init, open, refresh };
  })();

  function init() {
    for (const id of PANES) $("side-tab-" + id).addEventListener("click", () => show(id));
    search.init();
    git.init();
    document.addEventListener("keydown", (event) => {
      if (!(event.ctrlKey || event.metaKey) || !event.shiftKey || event.altKey) return;
      if (document.body.dataset.view !== "ide") return;
      const key = event.key.toLowerCase();
      const target = key === "f" ? "search" : key === "g" ? "git" : key === "e" ? "explorer" : null;
      if (!target) return;
      event.preventDefault();
      show(target);
    });
  }

  init();
  return { show, refreshGit: () => git.refresh({ quiet: true }), get pane() { return pane; } };
})();
