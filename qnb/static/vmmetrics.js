"use strict";

/* VM resource monitor: a header button left of the panel-layout buttons opens a popover with the VM's
 * spec (메모리 1GB, 1 코어 1 스레드, 6GB 스토리지) and a 2 × 2 grid of live charts — CPU, memory,
 * storage, network — sampled once a second while the popover is open. Each chart keeps the last
 * 10 / 20 / 30 samples. Rates come from consecutive raw counters (/api/vm/metrics). */
window.QNBVmMetrics = (() => {
  const INTERVAL = 1000;
  const WINDOWS = [10, 20, 30];
  const KEEP = 30;
  const METRICS = [
    { key: "cpu", title: "CPU", percent: true },
    { key: "mem", title: "메모리", percent: true },
    { key: "disk", title: "스토리지", percent: true },
    { key: "net", title: "네트워크", percent: false, series: [["rx", "수신 ↓"], ["tx", "송신 ↑"]] },
  ];

  let button, pop, timer = null, open = false, inflight = false;
  let prev = null, spec = null, errorText = "";
  let windowSize = Number(localStorage.getItem("qnb.vmMetrics.window")) || 30;
  if (!WINDOWS.includes(windowSize)) windowSize = 30;
  const history = []; // [{t (ms), cpu, mem, disk, rx, tx, detail}]
  const hover = {}; // metric key -> sample index under the pointer

  const $ = (id) => document.getElementById(id);
  const el = (tag, text, cls) => {
    const node = document.createElement(tag);
    if (text !== undefined && text !== null) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  };

  const bytes = (v) => {
    const units = ["B", "KB", "MB", "GB", "TB"];
    let i = 0;
    while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
    return (i === 0 || v >= 100 ? Math.round(v) : +v.toFixed(1)) + units[i];
  };
  const rate = (v) => bytes(v) + "/s";
  const pct = (v) => (v === null || v === undefined || !Number.isFinite(v) ? "–" : (v >= 10 || v === 0 ? Math.round(v) : v.toFixed(1)) + "%");

  /* ------------------------------ sampling ------------------------------ */

  async function poll() {
    if (!open || inflight) return;
    if (document.hidden) { schedule(); return; }
    inflight = true;
    try {
      const response = await fetch("/api/vm/metrics" + (spec ? "" : "?spec=1"), { credentials: "same-origin" });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
      if (data.spec) spec = data.spec;
      ingest(data.sample);
      errorText = "";
    } catch (error) {
      errorText = "지표를 읽지 못했습니다: " + error.message;
    } finally {
      inflight = false;
      render();
      schedule();
    }
  }

  function schedule() {
    clearTimeout(timer);
    if (open) timer = setTimeout(poll, INTERVAL);
  }

  function ingest(sample) {
    if (!sample) return;
    const now = Date.now();
    if (prev && sample.uptime > prev.uptime) {
      const dt = sample.uptime - prev.uptime;
      const dTotal = sample.cpu.total - prev.cpu.total;
      const cpu = dTotal > 0 ? Math.max(0, Math.min(100, 100 * (1 - (sample.cpu.idle - prev.cpu.idle) / dTotal))) : 0;
      const mem = sample.mem.total ? 100 * (1 - sample.mem.available / sample.mem.total) : 0;
      const diskUsed = sample.disk.total - sample.disk.free;
      const disk = sample.disk.total ? 100 * diskUsed / sample.disk.total : 0;
      const rx = Math.max(0, (sample.net.rx - prev.net.rx) / dt);
      const tx = Math.max(0, (sample.net.tx - prev.net.tx) / dt);
      history.push({
        t: now, cpu, mem, disk, rx, tx,
        detail: {
          memUsed: sample.mem.total - sample.mem.available, memTotal: sample.mem.total,
          diskUsed, diskTotal: sample.disk.total,
          read: Math.max(0, (sample.disk.read - prev.disk.read) / dt), written: Math.max(0, (sample.disk.written - prev.disk.written) / dt),
        },
      });
      if (history.length > KEEP) history.splice(0, history.length - KEEP);
    } else if (prev && sample.uptime < prev.uptime) {
      history.length = 0; // the VM restarted: counters began again
    }
    prev = sample;
  }

  /* ------------------------------ rendering ------------------------------ */

  const shown = () => history.slice(-windowSize);

  function cardValue(m, last) {
    if (!last) return { value: "–", sub: "측정 중…" };
    const d = last.detail;
    if (m.key === "cpu") return { value: pct(last.cpu), sub: spec ? `${spec.threads} 스레드 · 1초 평균` : "1초 평균" };
    if (m.key === "mem") return { value: pct(last.mem), sub: `${bytes(d.memUsed)} / ${bytes(d.memTotal)} 사용` };
    if (m.key === "disk") return { value: pct(last.disk), sub: `${bytes(d.diskUsed)} / ${bytes(d.diskTotal)} · 읽기 ${rate(d.read)} · 쓰기 ${rate(d.written)}` };
    return { value: rate(last.rx + last.tx), sub: null };
  }

  function render() {
    if (!pop || !open) return;
    const last = history.at(-1);
    pop.querySelector(".vmm-spec-main").textContent = spec ? spec.summary : "사양 확인 중…";
    pop.querySelector(".vmm-spec-sub").textContent = spec
      ? [spec.templateLabel && `${spec.templateLabel} 템플릿`, spec.cpuModel, spec.pids && `프로세스 최대 ${spec.pids}개`].filter(Boolean).join(" · ")
      : "";
    const err = pop.querySelector(".vmm-error");
    err.hidden = !errorText;
    err.textContent = errorText;
    for (const m of METRICS) {
      const card = pop.querySelector(`[data-metric="${m.key}"]`);
      const { value, sub } = cardValue(m, last);
      card.querySelector(".vmm-value").textContent = value;
      const subNode = card.querySelector(".vmm-sub");
      if (m.key === "net") {
        subNode.replaceChildren(...m.series.map(([k, label], i) => {
          const item = el("span", null, "vmm-legend-item");
          item.append(el("i", null, "vmm-swatch s" + (i + 1)), el("span", `${label} ${last ? rate(last[k]) : "–"}`));
          return item;
        }));
      } else subNode.textContent = sub;
      drawChart(card.querySelector("canvas"), m);
    }
    pop.querySelector(".vmm-count").textContent = `${Math.min(history.length, windowSize)} / ${windowSize}개 표시`;
    updateButton();
  }

  function updateButton() {
    const last = history.at(-1);
    const text = button.querySelector(".vmm-btn-text");
    text.textContent = last ? `CPU ${pct(last.cpu)} · MEM ${pct(last.mem)}` : "VM 리소스";
    if (!last) return; // keep the icon's resting shape until the first measurement
    // the icon's three bars mirror CPU / memory / storage use
    const bars = button.querySelectorAll(".vmm-glyph rect");
    [last.cpu, last.mem, last.disk].forEach((v, i) => {
      const h = Math.max(1.5, (v / 100) * 11);
      bars[i]?.setAttribute("y", String(13.5 - h));
      bars[i]?.setAttribute("height", String(h));
    });
  }

  const css = (name) => getComputedStyle(pop).getPropertyValue(name).trim();

  /* One series per chart (two for network), newest at the right, one slot per sample of the window.
     Percent charts share a fixed 0–100% axis; network scales to its own peak. */
  function drawChart(canvas, m) {
    const rect = canvas.getBoundingClientRect();
    const w = Math.max(1, rect.width), h = Math.max(1, rect.height);
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
    }
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    const data = shown();
    const keys = m.series ? m.series.map(([k]) => k) : [m.key];
    const peak = m.percent ? 100 : Math.max(1024, ...data.flatMap((s) => keys.map((k) => s[k])));
    const top = 15, bottom = h - 4, left = 2, right = w - 2; // band above `top` holds the axis label
    const slot = (right - left) / Math.max(1, windowSize - 1);
    const xAt = (i) => right - (data.length - 1 - i) * slot;
    const yAt = (v) => bottom - (Math.min(v, peak) / peak) * (bottom - top);
    // recessive hairline grid: 0, 50%, 100% (network: 0, half, peak)
    ctx.strokeStyle = css("--vmm-grid");
    ctx.lineWidth = 1;
    for (const f of [0, 0.5, 1]) {
      const y = Math.round(bottom - f * (bottom - top)) + 0.5;
      ctx.beginPath(); ctx.moveTo(left, y); ctx.lineTo(right, y); ctx.stroke();
    }
    ctx.fillStyle = css("--vmm-muted");
    ctx.font = "10px ui-monospace, Menlo, monospace";
    ctx.textAlign = "right";
    ctx.textBaseline = "top";
    ctx.fillText(m.percent ? "100%" : "최대 " + rate(peak), right, 1);
    keys.forEach((k, si) => {
      if (!data.length) return;
      const color = css(si === 0 ? "--vmm-s1" : "--vmm-s2");
      ctx.beginPath();
      data.forEach((s, i) => (i ? ctx.lineTo(xAt(i), yAt(s[k])) : ctx.moveTo(xAt(i), yAt(s[k]))));
      if (keys.length === 1 && data.length > 1) {
        ctx.save();
        ctx.lineTo(xAt(data.length - 1), bottom);
        ctx.lineTo(xAt(0), bottom);
        ctx.closePath();
        ctx.globalAlpha = 0.1;
        ctx.fillStyle = color;
        ctx.fill();
        ctx.restore();
        ctx.beginPath();
        data.forEach((s, i) => (i ? ctx.lineTo(xAt(i), yAt(s[k])) : ctx.moveTo(xAt(i), yAt(s[k]))));
      }
      ctx.strokeStyle = color;
      ctx.lineWidth = 2;
      ctx.lineJoin = ctx.lineCap = "round";
      ctx.stroke();
      // latest point, ringed with the surface so it reads where lines cross
      const lx = xAt(data.length - 1), ly = yAt(data.at(-1)[k]);
      ctx.beginPath(); ctx.arc(lx, ly, 4, 0, Math.PI * 2);
      ctx.fillStyle = color; ctx.fill();
      ctx.lineWidth = 2; ctx.strokeStyle = css("--vmm-surface"); ctx.stroke();
    });
    // hover crosshair
    const hi = hover[m.key];
    if (hi !== undefined && data[hi]) {
      const x = Math.round(xAt(hi)) + 0.5;
      ctx.strokeStyle = css("--vmm-muted");
      ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(x, top); ctx.lineTo(x, bottom); ctx.stroke();
      keys.forEach((k, si) => {
        ctx.beginPath(); ctx.arc(xAt(hi), yAt(data[hi][k]), 4, 0, Math.PI * 2);
        ctx.fillStyle = css(si === 0 ? "--vmm-s1" : "--vmm-s2"); ctx.fill();
        ctx.lineWidth = 2; ctx.strokeStyle = css("--vmm-surface"); ctx.stroke();
      });
    }
  }

  function tooltipFor(m, s) {
    const ago = Math.max(0, Math.round((Date.now() - s.t) / 1000));
    const when = ago === 0 ? "방금" : `${ago}초 전`;
    if (m.key === "net") return `${when} · 수신 ${rate(s.rx)} · 송신 ${rate(s.tx)}`;
    if (m.key === "mem") return `${when} · ${pct(s.mem)} (${bytes(s.detail.memUsed)})`;
    if (m.key === "disk") return `${when} · ${pct(s.disk)} · 읽기 ${rate(s.detail.read)} · 쓰기 ${rate(s.detail.written)}`;
    return `${when} · ${pct(s.cpu)}`;
  }

  function bindHover(card, m) {
    const canvas = card.querySelector("canvas");
    const tip = card.querySelector(".vmm-tip");
    const pick = (event) => {
      const data = shown();
      if (!data.length) return;
      const r = canvas.getBoundingClientRect();
      const slot = (r.width - 4) / Math.max(1, windowSize - 1);
      const fromRight = Math.round((r.right - 2 - event.clientX) / slot);
      const i = Math.max(0, Math.min(data.length - 1, data.length - 1 - fromRight));
      hover[m.key] = i;
      tip.hidden = false;
      tip.textContent = tooltipFor(m, data[i]);
      const x = r.right - 2 - (data.length - 1 - i) * slot - r.left;
      tip.style.left = Math.max(0, Math.min(r.width - tip.offsetWidth, x - tip.offsetWidth / 2)) + "px";
      drawChart(canvas, m);
    };
    canvas.addEventListener("pointermove", pick);
    canvas.addEventListener("pointerdown", pick);
    canvas.addEventListener("pointerleave", () => { delete hover[m.key]; tip.hidden = true; drawChart(canvas, m); });
  }

  /* ------------------------------ popover ------------------------------ */

  function buildPopover() {
    pop = el("div", null, "vmm-pop");
    pop.id = "vm-metrics-pop";
    pop.hidden = true;
    pop.setAttribute("role", "dialog");
    pop.setAttribute("aria-label", "가상 머신 리소스 지표");
    const head = el("div", null, "vmm-head");
    const close = el("button", "×", "vmm-close");
    close.type = "button";
    close.setAttribute("aria-label", "닫기");
    close.onclick = () => setOpen(false);
    head.append(el("strong", "가상 머신 리소스"), el("span", "● 1초마다 갱신", "vmm-live"), close);
    const specBox = el("div", null, "vmm-spec");
    specBox.append(el("div", "사양 확인 중…", "vmm-spec-main"), el("div", "", "vmm-spec-sub"));
    const bar = el("div", null, "vmm-bar");
    const seg = el("div", null, "vmm-seg");
    seg.setAttribute("role", "group");
    seg.setAttribute("aria-label", "표시할 측정 개수");
    for (const n of WINDOWS) {
      const b = el("button", `${n}개`);
      b.type = "button";
      b.setAttribute("aria-pressed", String(n === windowSize));
      b.onclick = () => {
        windowSize = n;
        localStorage.setItem("qnb.vmMetrics.window", String(n));
        seg.querySelectorAll("button").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
        render();
      };
      seg.append(b);
    }
    bar.append(el("span", "최근", "vmm-muted"), seg, el("span", "", "vmm-count vmm-muted"));
    const grid = el("div", null, "vmm-grid");
    for (const m of METRICS) {
      const card = el("section", null, "vmm-card");
      card.dataset.metric = m.key;
      const top = el("div", null, "vmm-card-top");
      top.append(el("span", m.title, "vmm-title"), el("span", "–", "vmm-value"));
      const chart = el("div", null, "vmm-chart");
      const canvas = el("canvas");
      canvas.setAttribute("role", "img");
      canvas.setAttribute("aria-label", `${m.title} 사용률 추이`);
      const tip = el("div", null, "vmm-tip");
      tip.hidden = true;
      chart.append(canvas, tip);
      card.append(top, chart, el("div", "", "vmm-sub"));
      grid.append(card);
      bindHover(card, m);
    }
    const err = el("div", null, "vmm-error");
    err.hidden = true;
    pop.append(head, specBox, bar, grid, err);
    document.body.append(pop);
    document.addEventListener("pointerdown", (e) => {
      if (open && !pop.contains(e.target) && !button.contains(e.target)) setOpen(false);
    });
    document.addEventListener("keydown", (e) => { if (open && e.key === "Escape") setOpen(false); });
    addEventListener("resize", () => open && place());
    document.addEventListener("visibilitychange", () => { if (!document.hidden && open) poll(); });
  }

  function place() {
    const r = button.getBoundingClientRect();
    const w = pop.offsetWidth;
    pop.style.top = r.bottom + 8 + "px";
    pop.style.left = Math.max(8, Math.min(innerWidth - w - 8, r.right - w)) + "px";
  }

  function setOpen(next) {
    open = next;
    pop.hidden = !open;
    button.setAttribute("aria-expanded", String(open));
    clearTimeout(timer);
    if (open) {
      // a long pause makes the next rate meaningless: start the series again
      if (history.length && Date.now() - history.at(-1).t > 5000) { history.length = 0; prev = null; }
      place();
      render();
      poll();
    }
  }

  function init() {
    button = $("vm-metrics-open");
    if (!button) return;
    buildPopover();
    button.onclick = () => setOpen(!open);
    // only in the IDE, like the panel-layout buttons it sits beside
    const layout = $("layout-controls");
    if (layout) {
      const sync = () => {
        button.hidden = layout.hidden;
        if (layout.hidden && open) setOpen(false);
      };
      new MutationObserver(sync).observe(layout, { attributes: true, attributeFilter: ["hidden"] });
      sync();
    }
    updateButton();
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
  return { open: () => setOpen(true), close: () => setOpen(false), _ingest: ingest, _history: history };
})();
