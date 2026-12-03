(function (root) {
  "use strict";

  const NODE_W = 176;
  const NODE_H = 74;

  const TOOL_CATALOG = [
    { name: "cat_verify", label: "cat_verify (.cat 형식 증명기)" },
    { name: "catdb_inspect", label: "catdb_inspect (CatDB 저장소 조회)" },
    { name: "catdb_migrate_preview", label: "catdb_migrate_preview (Σ/Δ/Π 미리보기)" },
    { name: "z3_analyze", label: "z3_analyze (Z3 분기/종료 분석)" },
    { name: "workspace_read", label: "workspace_read (워크스페이스 읽기)" },
  ];

  const DEFAULT_MODELS = [
    { id: "gemini-flash-latest", displayName: "Gemini Flash Latest (Recommended)" },
    { id: "gemini-3.5-flash", displayName: "Gemini 3.5 Flash" },
    { id: "gemini-3.5-flash-lite", displayName: "Gemini 3.5 Flash-Lite" },
    { id: "gemini-3.1-pro-preview", displayName: "Gemini 3.1 Pro Preview" },
    { id: "gemini-2.5-flash", displayName: "Gemini 2.5 Flash" },
  ];

  const DEFAULT_PRESETS = [
    {
      id: "traced_catdb_architect",
      name: "Tr^U 자기검증 범주형 DB 아키텍트",
      description: "Trace(Agent[cat_verify] ∘ Verifier[cat_dsl]): Gemini가 .cat 스키마/인스턴스를 설계하고 형식 검증기의 피드백 wire U를 루프백해 무결성을 증명합니다.",
      sampleInput: {
        goal: "부서(Dept)와 직원(Emp)이 있고 직원은 주부서(works_in)와 보조부서(sec_dept)를 갖는 범주형 데이터베이스 스키마와 샘플 인스턴스를 설계해줘.",
      },
      spec: {
        id: "traced_catdb_architect",
        name: "Tr^U 자기검증 범주형 DB 아키텍트",
        defaultModel: "gemini-flash-latest",
        root: {
          id: "trace_loop",
          kind: "trace",
          label: "Tr^U 자기치유 루프",
          gateField: "verified",
          maxIterations: 3,
          feedbackType: {
            diagnostics: { type: "string", required: true, default: "(초기 초안 작성)" },
            cat_source: { type: "string", required: false, default: "" },
          },
          body: {
            id: "architect_and_verify",
            kind: "compose",
            label: "설계 ∘ 형식검증",
            steps: [
              {
                id: "cat_architect",
                kind: "agent",
                label: "Gemini 스키마 설계자",
                tools: ["cat_verify"],
                temperature: 0.2,
                systemPrompt: "Design valid QNB .cat categorical database DSL with schemas, foreign keys, path equations, and instances.",
                promptTemplate: "요구사항:\n{{goal}}\n\n이전 피드백:\n{{diagnostics}}\n\n이전 초안:\n{{cat_source}}",
                dom: {
                  goal: { type: "string", required: true },
                  diagnostics: { type: "string", required: true },
                  cat_source: { type: "string", required: false },
                },
                cod: {
                  cat_source: { type: "string", required: true },
                  design_notes: { type: "string", required: true },
                },
              },
              {
                id: "cat_formal_gate",
                kind: "verifier",
                label: "QNB .cat 형식 검증기",
                mode: "cat_dsl",
                sourceField: "cat_source",
                gateField: "verified",
                diagnosticsField: "diagnostics",
                dom: {
                  cat_source: { type: "string", required: true },
                  design_notes: { type: "string", required: true },
                },
                cod: {
                  cat_source: { type: "string", required: true },
                  design_notes: { type: "string", required: true },
                  verified: { type: "boolean", required: true },
                  diagnostics: { type: "string", required: true },
                },
              },
            ],
          },
        },
      },
    },
    {
      id: "parallel_pullback_audit",
      name: "f ×_H g 병렬 합의(Pullback) 감사",
      description: "두 독립 Gemini 에이전트를 병렬 실행하고 파이버 기저 verdict 일치를 Pullback으로 검증해 중재합니다.",
      sampleInput: {
        artifact: "schema Transfer { entity Account { balance : int } }",
        criteria: "외래키 참조 무결성과 경계값 안전성 점검",
      },
      spec: {
        id: "parallel_pullback_audit",
        name: "f ×_H g 병렬 합의(Pullback) 감사",
        defaultModel: "gemini-flash-latest",
        root: {
          id: "audit_pullback",
          kind: "pullback",
          label: "Pullback 합의 (f ×_H g)",
          leftKey: "verdict",
          rightKey: "verdict",
          agreeField: "agreed",
          mediatorMode: "always",
          left: {
            id: "analyst_left",
            kind: "agent",
            label: "구조·타입 분석가",
            tools: ["cat_verify"],
            systemPrompt: "Audit structural correctness; set verdict to approve or revise.",
            promptTemplate: "대상:\n{{artifact}}\n기준: {{criteria}}",
            dom: { artifact: { type: "string", required: true }, criteria: { type: "string", required: true } },
            cod: {
              verdict: { type: "string", required: true, enum: ["approve", "revise"] },
              findings: { type: "string", required: true },
              confidence: { type: "integer", required: true },
            },
          },
          right: {
            id: "auditor_right",
            kind: "agent",
            label: "경계·불변식 감사관",
            tools: [],
            systemPrompt: "Audit invariants and edge cases; set verdict to approve or revise.",
            promptTemplate: "대상:\n{{artifact}}\n기준: {{criteria}}",
            dom: { artifact: { type: "string", required: true }, criteria: { type: "string", required: true } },
            cod: {
              verdict: { type: "string", required: true, enum: ["approve", "revise"] },
              findings: { type: "string", required: true },
              confidence: { type: "integer", required: true },
            },
          },
          mediator: {
            id: "pullback_mediator",
            kind: "agent",
            label: "Pullback 중재자",
            tools: [],
            systemPrompt: "Synthesize parallel audits into final_decision and action_items.",
            promptTemplate: "합의: {{agreed}} ({{fiber_value}})\n좌: {{left_findings}}\n우: {{right_findings}}",
            dom: {
              agreed: { type: "boolean", required: true },
              fiber_value: { type: "string", required: true },
            },
            cod: {
              final_decision: { type: "string", required: true },
              action_items: { type: "string", required: true },
            },
          },
        },
      },
    },
  ];

  function deepClone(obj) {
    return JSON.parse(JSON.stringify(obj));
  }

  function portFields(portObj) {
    if (!portObj || typeof portObj !== "object") return {};
    return portObj.fields && typeof portObj.fields === "object" ? portObj.fields : portObj;
  }

  function portSig(portObj) {
    const f = portFields(portObj);
    const keys = Object.keys(f);
    if (!keys.length) return "I";
    return keys.map((k) => `${k}:${typeof f[k] === "string" ? f[k] : (f[k]?.type || "string")}`).join(" ⊗ ");
  }

  function checkPortCompatibility(srcCod, dstDom) {
    const src = portFields(srcCod);
    const dst = portFields(dstDom);
    const errors = [];
    for (const [key, spec] of Object.entries(dst)) {
      const req = typeof spec === "object" ? spec.required !== false && spec.default === undefined : true;
      const dstType = typeof spec === "string" ? spec : (spec?.type || "string");
      if (!(key in src)) {
        if (req) errors.push(`누락된 배선 필드 \`${key}:${dstType}\``);
        continue;
      }
      const srcType = typeof src[key] === "string" ? src[key] : (src[key]?.type || "string");
      if (srcType !== dstType && !(srcType === "integer" && dstType === "number")) {
        errors.push(`타입 불일치 \`${key}\`: ${srcType} ≠ ${dstType}`);
      }
    }
    return errors;
  }

  function inferNodePorts(node) {
    if (!node || typeof node !== "object") return { dom: {}, cod: {} };
    if (node.kind === "agent" || node.kind === "verifier") {
      return { dom: portFields(node.dom), cod: portFields(node.cod) };
    }
    if (node.kind === "lens") {
      return { dom: portFields(node.dom), cod: portFields(node.cod) };
    }
    if (node.kind === "compose") {
      const steps = node.steps || [];
      if (!steps.length) return { dom: {}, cod: {} };
      return { dom: inferNodePorts(steps[0]).dom, cod: inferNodePorts(steps[steps.length - 1]).cod };
    }
    if (node.kind === "parallel") {
      const dom = {};
      const cod = {};
      for (const b of node.branches || []) {
        const p = inferNodePorts(b);
        Object.assign(dom, p.dom);
        Object.assign(cod, p.cod);
      }
      return { dom, cod };
    }
    if (node.kind === "coproduct") {
      const dom = {};
      let cod = {};
      const branches = Object.values(node.branches || {});
      for (const b of branches) {
        const p = inferNodePorts(b);
        Object.assign(dom, p.dom);
        cod = { ...cod, ...p.cod };
      }
      dom[node.routeField || "route"] = { type: "string", required: true };
      return { dom, cod };
    }
    if (node.kind === "pullback") {
      const lp = inferNodePorts(node.left);
      const rp = inferNodePorts(node.right);
      const mp = node.mediator ? inferNodePorts(node.mediator) : { cod: {} };
      const cod = {
        [node.agreeField || "agreed"]: { type: "boolean", required: true },
        fiber_value: { type: "string", required: true },
        ...mp.cod,
      };
      return { dom: { ...lp.dom, ...rp.dom }, cod };
    }
    if (node.kind === "trace") {
      const bp = inferNodePorts(node.body);
      const fb = portFields(node.feedbackType);
      const dom = {};
      for (const [k, v] of Object.entries(bp.dom)) {
        if (!(k in fb)) dom[k] = v;
      }
      return { dom, cod: bp.cod };
    }
    return { dom: {}, cod: {} };
  }

  function layoutWiringDiagram(spec, options = {}) {
    const root = spec && spec.root && typeof spec.root === "object" ? spec.root : spec;
    const overrides = options.customPositions || {};
    const boxes = [];
    const frames = [];
    const wires = [];
    const ports = [];

    function measure(node) {
      if (!node || typeof node !== "object") return [NODE_W, NODE_H];
      if (node.kind === "agent" || node.kind === "verifier") return [NODE_W, NODE_H];
      if (node.kind === "lens" || node.kind === "trace") {
        const [cw, ch] = measure(node.children?.[0] || node.inner || node.body);
        return [cw + 56, ch + 62];
      }
      if (node.kind === "compose") {
        const steps = node.steps || [];
        if (!steps.length) return [190, 96];
        const dims = steps.map(measure);
        const w = dims.reduce((s, d) => s + d[0], 0) + 48 * (dims.length - 1) + 40;
        const h = Math.max(...dims.map((d) => d[1])) + 48;
        return [w, h];
      }
      if (node.kind === "pullback") {
        const [lw, lh] = measure(node.left);
        const [rw, rh] = measure(node.right);
        const col1W = Math.max(lw, rw);
        const col1H = lh + rh + 24;
        if (node.mediator) {
          const [mw, mh] = measure(node.mediator);
          return [col1W + mw + 100, Math.max(col1H, mh) + 56];
        }
        return [col1W + 52, col1H + 54];
      }
      const list = node.kind === "coproduct" ? Object.values(node.branches || {}) : (node.branches || []);
      if (!list.length) return [200, 110];
      const dims = list.map(measure);
      const w = Math.max(...dims.map((d) => d[0])) + 54;
      const h = dims.reduce((s, d) => s + d[1], 0) + 22 * (dims.length - 1) + 54;
      return [w, h];
    }

    function place(node, rawX, rawY, w, h) {
      if (!node || typeof node !== "object") return { inPt: [rawX, rawY + h / 2], outPt: [rawX + w, rawY + h / 2] };
      const id = node.id || "node";
      const ov = overrides[id];
      const x = ov ? ov.x : rawX;
      const y = ov ? ov.y : rawY;
      const inPt = [x, y + h / 2];
      const outPt = [x + w, y + h / 2];
      const pTypes = inferNodePorts(node);

      if (node.kind === "agent" || node.kind === "verifier") {
        const box = {
          id,
          kind: node.kind,
          label: node.label || id,
          x,
          y,
          w,
          h,
          domSig: portSig(pTypes.dom),
          codSig: portSig(pTypes.cod),
          tools: Array.isArray(node.tools) ? node.tools.slice() : [],
          mode: node.mode || null,
        };
        boxes.push(box);
        ports.push({ id: `${id}:in`, nodeId: id, dir: "in", x: inPt[0], y: inPt[1], sig: box.domSig });
        ports.push({ id: `${id}:out`, nodeId: id, dir: "out", x: outPt[0], y: outPt[1], sig: box.codSig });
        return { inPt, outPt };
      }

      frames.push({ id, kind: node.kind, label: node.label || id, x, y, w, h, domSig: portSig(pTypes.dom), codSig: portSig(pTypes.cod) });

      if (node.kind === "lens" || node.kind === "trace") {
        const child = node.kind === "lens" ? node.inner : node.body;
        const [cw, ch] = measure(child);
        const cx = x + (w - cw) / 2;
        const cy = y + 34 + (h - 48 - ch) / 2;
        const { inPt: cin, outPt: cout } = place(child, cx, cy, cw, ch);
        wires.push({ from: `${id}:in`, to: `${child?.id || "c"}:in`, x1: inPt[0], y1: inPt[1], x2: cin[0], y2: cin[1], kind: "entry", label: portSig(pTypes.dom) });
        wires.push({ from: `${child?.id || "c"}:out`, to: `${id}:out`, x1: cout[0], y1: cout[1], x2: outPt[0], y2: outPt[1], kind: "exit", label: portSig(pTypes.cod) });
        if (node.kind === "trace") {
          wires.push({
            from: `${child?.id || "c"}:out`,
            to: `${child?.id || "c"}:in`,
            x1: cout[0],
            y1: cout[1],
            x2: cin[0],
            y2: cin[1],
            loopTop: y + 18,
            kind: "trace",
            label: `U: ${portSig(node.feedbackType)}`,
          });
        }
        return { inPt, outPt };
      }

      if (node.kind === "compose") {
        let curX = x + 20;
        let prevOut = inPt;
        let prevId = `${id}:in`;
        for (const step of node.steps || []) {
          const [cw, ch] = measure(step);
          const cy = y + 28 + (h - 38 - ch) / 2;
          const { inPt: cin, outPt: cout } = place(step, curX, cy, cw, ch);
          wires.push({
            from: prevId,
            to: `${step.id}:in`,
            x1: prevOut[0],
            y1: prevOut[1],
            x2: cin[0],
            y2: cin[1],
            kind: "wire",
            label: portSig(inferNodePorts(step).dom),
          });
          prevOut = cout;
          prevId = `${step.id}:out`;
          curX += cw + 48;
        }
        wires.push({ from: prevId, to: `${id}:out`, x1: prevOut[0], y1: prevOut[1], x2: outPt[0], y2: outPt[1], kind: "exit", label: portSig(pTypes.cod) });
        return { inPt, outPt };
      }

      if (node.kind === "pullback") {
        const [lw, lh] = measure(node.left);
        const [rw, rh] = measure(node.right);
        const lRes = place(node.left, x + 22, y + 32, lw, lh);
        const rRes = place(node.right, x + 22, y + 32 + lh + 22, rw, rh);
        wires.push({ from: `${id}:in`, to: `${node.left?.id || "l"}:in`, x1: inPt[0], y1: inPt[1], x2: lRes.inPt[0], y2: lRes.inPt[1], kind: "wire", label: "π₁" });
        wires.push({ from: `${id}:in`, to: `${node.right?.id || "r"}:in`, x1: inPt[0], y1: inPt[1], x2: rRes.inPt[0], y2: rRes.inPt[1], kind: "wire", label: "π₂" });
        if (node.mediator) {
          const [mw, mh] = measure(node.mediator);
          const mx = x + Math.max(lw, rw) + 68;
          const my = y + 32 + (h - 44 - mh) / 2;
          const mRes = place(node.mediator, mx, my, mw, mh);
          wires.push({ from: `${node.left?.id}:out`, to: `${node.mediator.id}:in`, x1: lRes.outPt[0], y1: lRes.outPt[1], x2: mRes.inPt[0], y2: mRes.inPt[1], kind: "pullback", label: node.leftKey || "verdict" });
          wires.push({ from: `${node.right?.id}:out`, to: `${node.mediator.id}:in`, x1: rRes.outPt[0], y1: rRes.outPt[1], x2: mRes.inPt[0], y2: mRes.inPt[1], kind: "pullback", label: node.rightKey || "verdict" });
          wires.push({ from: `${node.mediator.id}:out`, to: `${id}:out`, x1: mRes.outPt[0], y1: mRes.outPt[1], x2: outPt[0], y2: outPt[1], kind: "exit", label: "×_H" });
        } else {
          wires.push({ from: `${node.left?.id}:out`, to: `${id}:out`, x1: lRes.outPt[0], y1: lRes.outPt[1], x2: outPt[0], y2: outPt[1], kind: "pullback", label: node.leftKey || "verdict" });
          wires.push({ from: `${node.right?.id}:out`, to: `${id}:out`, x1: rRes.outPt[0], y1: rRes.outPt[1], x2: outPt[0], y2: outPt[1], kind: "pullback", label: node.rightKey || "verdict" });
        }
        return { inPt, outPt };
      }

      const entries = node.kind === "coproduct"
        ? Object.entries(node.branches || {}).map(([tag, b]) => ({ tag, node: b }))
        : (node.branches || []).map((b, i) => ({ tag: `⊗${i + 1}`, node: b }));
      let curY = y + 34;
      for (const item of entries) {
        const [cw, ch] = measure(item.node);
        const cx = x + (w - cw) / 2;
        const res = place(item.node, cx, curY, cw, ch);
        const wk = node.kind === "coproduct" ? "coproduct" : "wire";
        wires.push({ from: `${id}:in`, to: `${item.node?.id}:in`, x1: inPt[0], y1: inPt[1], x2: res.inPt[0], y2: res.inPt[1], kind: wk, label: item.tag });
        wires.push({ from: `${item.node?.id}:out`, to: `${id}:out`, x1: res.outPt[0], y1: res.outPt[1], x2: outPt[0], y2: outPt[1], kind: wk, label: "" });
        curY += ch + 22;
      }
      return { inPt, outPt };
    }

    const [tw, th] = measure(root);
    place(root, 40, 30, tw, th);
    return { boxes, frames, wires, ports, width: Math.ceil(tw + 80), height: Math.ceil(th + 60) };
  }

  function hitTestDiagram(layout, x, y) {
    if (!layout) return null;
    for (const port of layout.ports || []) {
      const dx = x - port.x;
      const dy = y - port.y;
      if (dx * dx + dy * dy <= 64) {
        return { type: "port", id: port.id, item: port };
      }
    }
    for (let i = (layout.boxes || []).length - 1; i >= 0; i--) {
      const b = layout.boxes[i];
      if (x >= b.x && x <= b.x + b.w && y >= b.y && y <= b.y + b.h) {
        return { type: "box", id: b.id, item: b };
      }
    }
    for (let i = (layout.frames || []).length - 1; i >= 0; i--) {
      const f = layout.frames[i];
      if (x >= f.x && x <= f.x + f.w && y >= f.y && y <= f.y + f.h) {
        return { type: "frame", id: f.id, item: f };
      }
    }
    return null;
  }

  function collectIds(node, set = new Set()) {
    if (!node || typeof node !== "object") return set;
    if (node.id) set.add(node.id);
    if (Array.isArray(node.steps)) node.steps.forEach((s) => collectIds(s, set));
    if (Array.isArray(node.branches)) node.branches.forEach((b) => collectIds(b, set));
    else if (node.branches && typeof node.branches === "object") Object.values(node.branches).forEach((b) => collectIds(b, set));
    if (node.left) collectIds(node.left, set);
    if (node.right) collectIds(node.right, set);
    if (node.mediator) collectIds(node.mediator, set);
    if (node.body) collectIds(node.body, set);
    if (node.inner) collectIds(node.inner, set);
    return set;
  }

  function nextId(root, prefix) {
    const used = collectIds(root);
    let idx = 1;
    while (used.has(`${prefix}_${idx}`)) idx++;
    return `${prefix}_${idx}`;
  }

  function findNode(node, id) {
    if (!node || typeof node !== "object") return null;
    if (node.id === id) return node;
    const kids = [];
    if (Array.isArray(node.steps)) kids.push(...node.steps);
    if (Array.isArray(node.branches)) kids.push(...node.branches);
    else if (node.branches && typeof node.branches === "object") kids.push(...Object.values(node.branches));
    if (node.left) kids.push(node.left);
    if (node.right) kids.push(node.right);
    if (node.mediator) kids.push(node.mediator);
    if (node.body) kids.push(node.body);
    if (node.inner) kids.push(node.inner);
    for (const k of kids) {
      const hit = findNode(k, id);
      if (hit) return hit;
    }
    return null;
  }

  function replaceNode(node, targetId, replacement) {
    if (!node || typeof node !== "object") return node;
    if (node.id === targetId) return replacement;
    if (Array.isArray(node.steps)) {
      node.steps = node.steps.map((s) => replaceNode(s, targetId, replacement)).filter(Boolean);
    }
    if (Array.isArray(node.branches)) {
      node.branches = node.branches.map((b) => replaceNode(b, targetId, replacement)).filter(Boolean);
    } else if (node.branches && typeof node.branches === "object") {
      for (const k of Object.keys(node.branches)) {
        node.branches[k] = replaceNode(node.branches[k], targetId, replacement);
      }
    }
    if (node.left) node.left = replaceNode(node.left, targetId, replacement);
    if (node.right) node.right = replaceNode(node.right, targetId, replacement);
    if (node.mediator) node.mediator = replaceNode(node.mediator, targetId, replacement);
    if (node.body) node.body = replaceNode(node.body, targetId, replacement);
    if (node.inner) node.inner = replaceNode(node.inner, targetId, replacement);
    return node;
  }

  function mutateWorkflow(spec, action) {
    const next = deepClone(spec);
    if (!next.root || typeof next.root !== "object") return next;
    const root = next.root;
    const targetId = action.targetId || root.id;
    const target = findNode(root, targetId) || root;
    const tp = inferNodePorts(target);

    if (action.type === "updateNode") {
      Object.assign(target, action.patch || {});
      return next;
    }

    if (action.type === "addAgent" || action.type === "addVerifier") {
      const newBox = action.type === "addAgent"
        ? {
            id: nextId(root, "agent"),
            kind: "agent",
            label: action.label || "새 Gemini 에이전트",
            tools: [],
            temperature: 0.2,
            systemPrompt: "Process input and emit concise structured JSON.",
            promptTemplate: "입력:\n{{$json}}",
            dom: deepClone(tp.cod && Object.keys(tp.cod).length ? tp.cod : { input: { type: "string", required: true } }),
            cod: { summary: { type: "string", required: true } },
          }
        : {
            id: nextId(root, "verifier"),
            kind: "verifier",
            label: action.label || "형식 검증기",
            mode: "required_fields",
            sourceField: Object.keys(tp.cod)[0] || "summary",
            gateField: "verified",
            diagnosticsField: "diagnostics",
            dom: deepClone(tp.cod && Object.keys(tp.cod).length ? tp.cod : { summary: { type: "string", required: true } }),
            cod: {
              ...deepClone(tp.cod),
              verified: { type: "boolean", required: true },
              diagnostics: { type: "string", required: true },
            },
          };

      if (target.kind === "compose" && Array.isArray(target.steps)) {
        target.steps.push(newBox);
      } else {
        const comp = {
          id: nextId(root, "compose"),
          kind: "compose",
          label: `${target.label || target.id} ∘ ${newBox.label}`,
          steps: [deepClone(target), newBox],
        };
        next.root = replaceNode(root, target.id, comp);
      }
      return next;
    }

    if (action.type === "wrapTrace") {
      if (target.kind === "trace") return next;
      const wrapped = {
        id: nextId(root, "trace"),
        kind: "trace",
        label: "Tr^U 루프",
        gateField: "verified",
        maxIterations: 3,
        feedbackType: { diagnostics: { type: "string", required: true, default: "" } },
        body: deepClone(target),
      };
      next.root = replaceNode(root, target.id, wrapped);
      return next;
    }

    if (action.type === "wrapParallel") {
      const sibling = {
        id: nextId(root, "branch"),
        kind: "agent",
        label: "병렬 분석기 B",
        tools: [],
        systemPrompt: "Independent parallel analysis.",
        promptTemplate: "입력:\n{{$json}}",
        dom: deepClone(tp.dom),
        cod: { alt_notes: { type: "string", required: true } },
      };
      const wrapped = {
        id: nextId(root, "parallel"),
        kind: "parallel",
        mode: "fanout",
        label: "텐서 병렬 (f ⊗ g)",
        branches: [deepClone(target), sibling],
      };
      next.root = replaceNode(root, target.id, wrapped);
      return next;
    }

    if (action.type === "wrapLens") {
      if (target.kind === "lens") return next;
      const keys = Object.keys(tp.dom);
      const firstKey = keys[0] || "input";
      const outKeys = Object.keys(tp.cod);
      const outKey = outKeys[0] || firstKey;
      const wrapped = {
        id: nextId(root, "lens"),
        kind: "lens",
        label: `Lens (${firstKey})`,
        focus: { [firstKey]: firstKey },
        putBack: { [outKey]: firstKey },
        dom: deepClone(tp.dom),
        cod: { ...deepClone(tp.dom), [firstKey]: { type: "string", required: true } },
        inner: deepClone(target),
      };
      next.root = replaceNode(root, target.id, wrapped);
      return next;
    }

    if (action.type === "deleteNode") {
      if (target.id === root.id) return next;
      function strip(node) {
        if (!node || typeof node !== "object") return node;
        if (Array.isArray(node.steps)) {
          node.steps = node.steps.filter((s) => s.id !== target.id).map(strip);
          if (node.steps.length === 1) return node.steps[0];
        }
        if (Array.isArray(node.branches)) {
          node.branches = node.branches.filter((b) => b.id !== target.id).map(strip);
          if (node.branches.length === 1) return node.branches[0];
        }
        if (node.kind === "trace" && node.body?.id === target.id) return node;
        if (node.kind === "lens" && node.inner?.id === target.id) return node;
        if (node.mediator && node.mediator.id === target.id) {
          delete node.mediator;
        }
        return node;
      }
      next.root = strip(root);
      return next;
    }

    return next;
  }

  // =========================================================================
  // Canvas Geometry Helpers & Browser Controller
  // =========================================================================

  function roundRect(ctx, x, y, w, h, r) {
    const rr = Math.min(r || 0, Math.abs(w) / 2, Math.abs(h) / 2);
    ctx.beginPath();
    ctx.moveTo(x + rr, y);
    ctx.arcTo(x + w, y, x + w, y + h, rr);
    ctx.arcTo(x + w, y + h, x, y + h, rr);
    ctx.arcTo(x, y + h, x, y, rr);
    ctx.arcTo(x, y, x + w, y, rr);
    ctx.closePath();
  }

  function drawArrow(ctx, x, y, dx, dy, color) {
    const len = Math.hypot(dx, dy) || 1;
    const ux = dx / len;
    const uy = dy / len;
    const size = 6.5;
    ctx.save();
    ctx.fillStyle = color;
    ctx.beginPath();
    ctx.moveTo(x, y);
    ctx.lineTo(x - ux * size - uy * (size * 0.55), y - uy * size + ux * (size * 0.55));
    ctx.lineTo(x - ux * size + uy * (size * 0.55), y - uy * size - ux * (size * 0.55));
    ctx.closePath();
    ctx.fill();
    ctx.restore();
  }

  function truncate(str, maxLen) {
    const s = String(str ?? "");
    if (!maxLen || s.length <= maxLen) return s;
    return s.slice(0, Math.max(1, maxLen - 1)) + "…";
  }

  function createBrowserController() {
    const $ = (id) => (typeof document !== "undefined" ? document.getElementById(id) : null);

    let host = null;
    let mounted = false;
    let presets = deepClone(DEFAULT_PRESETS);
    let savedWorkflows = [];
    let currentSpec = deepClone(DEFAULT_PRESETS[0].spec);
    let currentInputs = deepClone(DEFAULT_PRESETS[0].sampleInput);
    let selectedId = null;
    let hoveredId = null;
    let compileResult = null;
    let runResult = null;
    let runtimeStatus = new Map();
    let models = [...DEFAULT_MODELS];
    let agentConfig = { hasAccountKey: false, hasEnvKey: false, keyHint: "", defaultModel: "gemini-flash-latest" };
    let zoom = 1;
    let panX = 12;
    let panY = 12;
    let customPositions = {};
    let dragState = null;
    let running = false;
    let keyPanelOpen = false;

    function themeColors() {
      const dark = typeof document !== "undefined" && document.documentElement.dataset.ideTheme === "dark";
      return dark
        ? {
            bg: "#171715",
            grid: "rgba(255,255,255,0.045)",
            frameBg: "rgba(255,255,255,0.03)",
            frameBorder: "#45423c",
            boxBg: "#23221f",
            boxBorder: "#56534b",
            verifierBg: "#1b2722",
            verifierBorder: "#3b8266",
            accent: "#f59e0b",
            text: "#faf9f6",
            muted: "#a8a49b",
            wire: "#9ca3af",
            traceWire: "#fb7185",
            pullbackWire: "#38bdf8",
            coproductWire: "#c084fc",
            ok: "#4ade80",
            retry: "#fbbf24",
            error: "#f87171",
            skipped: "#6b7280",
          }
        : {
            bg: "#fbfaf7",
            grid: "rgba(20,20,19,0.045)",
            frameBg: "rgba(20,20,19,0.025)",
            frameBorder: "#d6d1c6",
            boxBg: "#ffffff",
            boxBorder: "#c4bfb4",
            verifierBg: "#eefaf4",
            verifierBorder: "#15803d",
            accent: "#d97706",
            text: "#141413",
            muted: "#6b685f",
            wire: "#57534e",
            traceWire: "#e11d48",
            pullbackWire: "#0284c7",
            coproductWire: "#7c3aed",
            ok: "#15803d",
            retry: "#b45309",
            error: "#dc2626",
            skipped: "#9ca3af",
          };
    }

    function statusMsg(text, isError = false) {
      const el = $("viz-agents-status");
      if (!el) return;
      el.textContent = text;
      el.classList.toggle("error", Boolean(isError));
    }

    function layout() {
      const l = layoutWiringDiagram(currentSpec, { customPositions });
      if (!selectedId && l.boxes[0]) selectedId = l.boxes[0].id;
      return l;
    }

    function draw() {
      const canvas = $("viz-agents-canvas");
      if (!canvas) return;
      const rect = canvas.getBoundingClientRect();
      if (rect.width < 20 || rect.height < 20) return;
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const cw = Math.round(rect.width * dpr);
      const ch = Math.round(rect.height * dpr);
      if (canvas.width !== cw || canvas.height !== ch) {
        canvas.width = cw;
        canvas.height = ch;
      }
      const ctx = canvas.getContext("2d");
      const C = themeColors();
      const diag = layout();

      ctx.save();
      ctx.scale(dpr, dpr);
      ctx.fillStyle = C.bg;
      ctx.fillRect(0, 0, rect.width, rect.height);

      // Subtle categorical paper grid
      const step = 28 * zoom;
      if (step >= 8) {
        ctx.strokeStyle = C.grid;
        ctx.lineWidth = 1;
        ctx.beginPath();
        for (let gx = ((panX % step) + step) % step; gx < rect.width; gx += step) {
          ctx.moveTo(gx, 0);
          ctx.lineTo(gx, rect.height);
        }
        for (let gy = ((panY % step) + step) % step; gy < rect.height; gy += step) {
          ctx.moveTo(0, gy);
          ctx.lineTo(rect.width, gy);
        }
        ctx.stroke();
      }

      ctx.translate(panX, panY);
      ctx.scale(zoom, zoom);

      // 1. Operadic Frames (compose, parallel, coproduct, pullback, trace, lens)
      for (const f of diag.frames) {
        const isSel = selectedId === f.id;
        const st = runtimeStatus.get(f.id);
        ctx.save();
        ctx.fillStyle = C.frameBg;
        ctx.strokeStyle = isSel ? C.accent : (st?.status === "mediated" ? C.pullbackWire : C.frameBorder);
        ctx.lineWidth = isSel ? 2 : 1.25;
        ctx.setLineDash(f.kind === "trace" ? [7, 4] : f.kind === "lens" ? [3, 3] : [5, 3]);
        roundRect(ctx, f.x, f.y, f.w, f.h, 12);
        ctx.fill();
        ctx.stroke();
        ctx.restore();

        ctx.fillStyle = isSel ? C.accent : C.muted;
        ctx.font = "600 11px ui-monospace, SFMono-Regular, monospace";
        const badge = st?.iterations ? `${f.label} · iter ${st.iterations}/${st.maxIterations}` :
          st?.agreed !== undefined ? `${f.label} · ${st.agreed ? "✓ 합의" : "⇄ 중재"}` : f.label;
        ctx.fillText(badge, f.x + 12, f.y + 18);
      }

      // 2. Monoidal Wires & Traced Feedback Loops
      for (const w of diag.wires) {
        ctx.save();
        const color = w.kind === "trace" ? C.traceWire : w.kind === "pullback" ? C.pullbackWire : w.kind === "coproduct" ? C.coproductWire : C.wire;
        ctx.strokeStyle = color;
        ctx.lineWidth = w.kind === "trace" ? 2 : 1.5;
        if (w.kind === "trace") ctx.setLineDash([6, 4]);
        ctx.beginPath();
        if (w.kind === "trace" && typeof w.loopTop === "number") {
          const r = 12;
          ctx.moveTo(w.x1, w.y1 - 8);
          ctx.lineTo(w.x1 + 16, w.y1 - 8);
          ctx.quadraticCurveTo(w.x1 + 26, w.y1 - 8, w.x1 + 26, w.y1 - 8 - r);
          ctx.lineTo(w.x1 + 26, w.loopTop + r);
          ctx.quadraticCurveTo(w.x1 + 26, w.loopTop, w.x1 + 16, w.loopTop);
          ctx.lineTo(w.x2 - 16, w.loopTop);
          ctx.quadraticCurveTo(w.x2 - 26, w.loopTop, w.x2 - 26, w.loopTop + r);
          ctx.lineTo(w.x2 - 26, w.y2 - 8 - r);
          ctx.quadraticCurveTo(w.x2 - 26, w.y2 - 8, w.x2 - 16, w.y2 - 8);
          ctx.lineTo(w.x2, w.y2 - 8);
          ctx.stroke();
          drawArrow(ctx, w.x2, w.y2 - 8, 1, 0, color);
          ctx.fillStyle = color;
          ctx.font = "600 10px ui-monospace, SFMono-Regular, monospace";
          ctx.fillText(w.label, (w.x1 + w.x2) / 2 - 42, w.loopTop - 5);
        } else {
          const mx = (w.x1 + w.x2) / 2;
          ctx.moveTo(w.x1, w.y1);
          ctx.bezierCurveTo(mx, w.y1, mx, w.y2, w.x2, w.y2);
          ctx.stroke();
          drawArrow(ctx, w.x2, w.y2, 1, 0, color);
          if (w.label) {
            ctx.fillStyle = C.muted;
            ctx.font = "500 9.5px ui-monospace, SFMono-Regular, monospace";
            ctx.fillText(truncate(w.label, 22), mx - 24, (w.y1 + w.y2) / 2 - 5);
          }
        }
        ctx.restore();
      }

      // 3. Morphism Boxes (AgentBox / VerifierBox)
      for (const b of diag.boxes) {
        const isSel = selectedId === b.id;
        const isHov = hoveredId === b.id;
        const st = runtimeStatus.get(b.id);
        ctx.save();
        ctx.fillStyle = b.kind === "verifier" ? C.verifierBg : C.boxBg;
        let border = b.kind === "verifier" ? C.verifierBorder : C.boxBorder;
        if (st?.status === "ok") border = C.ok;
        else if (st?.status === "retry") border = C.retry;
        else if (st?.status === "error") border = C.error;
        else if (st?.status === "skipped") border = C.skipped;
        if (isSel) border = C.accent;

        ctx.strokeStyle = border;
        ctx.lineWidth = isSel ? 2.4 : isHov ? 2 : 1.4;
        roundRect(ctx, b.x, b.y, b.w, b.h, 10);
        ctx.fill();
        ctx.stroke();

        // Top badge
        ctx.fillStyle = b.kind === "verifier" ? C.verifierBorder : C.accent;
        ctx.font = "700 9.5px ui-monospace, SFMono-Regular, monospace";
        const kindTag = b.kind === "verifier" ? `✓ VERIFIER (${b.mode || "check"})` :
          (b.tools?.length ? `⊗ AGENT · Poly(${b.tools.length})` : "⊗ GEMINI AGENT");
        ctx.fillText(truncate(kindTag, 26), b.x + 10, b.y + 17);

        // Title
        ctx.fillStyle = C.text;
        ctx.font = "700 12px system-ui, sans-serif";
        ctx.fillText(truncate(b.label, 20), b.x + 10, b.y + 36);

        // Signature / Runtime Pill
        ctx.fillStyle = st ? (C[st.status] || C.muted) : C.muted;
        ctx.font = "500 9.5px ui-monospace, SFMono-Regular, monospace";
        const sub = st ? `${st.status.toUpperCase()} · ${st.durationMs ?? 0}ms` : `${truncate(b.domSig, 11)} → ${truncate(b.codSig, 11)}`;
        ctx.fillText(sub, b.x + 10, b.y + 56);
        ctx.restore();
      }

      // 4. Ports
      for (const p of diag.ports) {
        ctx.save();
        ctx.fillStyle = p.dir === "in" ? C.bg : C.accent;
        ctx.strokeStyle = C.accent;
        ctx.lineWidth = 1.6;
        ctx.beginPath();
        ctx.arc(p.x, p.y, 4.2, 0, Math.PI * 2);
        ctx.fill();
        ctx.stroke();
        ctx.restore();
      }

      ctx.restore();
    }

    function fitView() {
      const canvas = $("viz-agents-canvas");
      if (!canvas) return;
      const rect = canvas.getBoundingClientRect();
      const diag = layout();
      if (rect.width < 20 || rect.height < 20 || !diag.width || !diag.height) return;
      const sx = (rect.width - 24) / diag.width;
      const sy = (rect.height - 24) / diag.height;
      zoom = Math.max(0.45, Math.min(1.4, Math.min(sx, sy)));
      panX = Math.max(8, (rect.width - diag.width * zoom) / 2);
      panY = Math.max(8, (rect.height - diag.height * zoom) / 2);
      draw();
    }

    function canvasToWorld(clientX, clientY) {
      const canvas = $("viz-agents-canvas");
      const rect = canvas.getBoundingClientRect();
      return [(clientX - rect.left - panX) / zoom, (clientY - rect.top - panY) / zoom];
    }

    async function compileNow() {
      if (!host) return;
      try {
        const res = await host.api("agents/compile", { spec: currentSpec });
        compileResult = res;
        renderCertificates();
        renderInputForm();
        draw();
        statusMsg(res.ok ? `✓ 범주 정적 검증 통과 (${res.certificates.length}개 증명서)` : `✕ 타입/배선 오류 ${res.errors.length}건`, !res.ok);
        return res;
      } catch (err) {
        statusMsg(err.message, true);
        return null;
      }
    }

    function renderCertificates() {
      const box = $("viz-agents-certs");
      if (!box) return;
      box.replaceChildren();
      if (!compileResult) return;
      for (const err of compileResult.errors || []) {
        const pill = document.createElement("span");
        pill.className = "agent-cert-pill error";
        pill.textContent = `✕ ${err.nodeId}: ${err.message}`;
        box.append(pill);
      }
      for (const warn of compileResult.warnings || []) {
        const pill = document.createElement("span");
        pill.className = "agent-cert-pill warn";
        pill.textContent = `! ${warn.message}`;
        box.append(pill);
      }
      for (const cert of compileResult.certificates || []) {
        const pill = document.createElement("span");
        pill.className = "agent-cert-pill ok";
        pill.textContent = `✓ ${cert.detail}`;
        box.append(pill);
      }
    }

    function renderInspector() {
      const box = $("viz-agents-inspector");
      if (!box) return;
      box.replaceChildren();
      const root = currentSpec.root || currentSpec;
      const node = selectedId ? findNode(root, selectedId) : root;
      if (!node) return;

      const head = document.createElement("div");
      head.className = "agent-insp-head";
      const badge = document.createElement("span");
      badge.className = "agent-kind-pill";
      badge.textContent = node.kind;
      const title = document.createElement("strong");
      title.textContent = node.label || node.id;
      head.append(badge, title);
      box.append(head);

      const grid = document.createElement("div");
      grid.className = "agent-insp-grid";

      const addInput = (labelText, value, onChange, multiline = false) => {
        const lbl = document.createElement("label");
        lbl.textContent = labelText;
        const el = document.createElement(multiline ? "textarea" : "input");
        if (!multiline) el.type = "text";
        else el.rows = 3;
        el.value = value ?? "";
        el.onchange = () => {
          onChange(el.value);
          compileNow();
          draw();
        };
        lbl.append(el);
        grid.append(lbl);
      };

      addInput("노드 라벨", node.label || "", (v) => { node.label = v; });

      if (node.kind === "agent") {
        const modelLbl = document.createElement("label");
        modelLbl.textContent = "모델 오버라이드 (비우면 상단 기본 모델)";
        const sel = document.createElement("select");
        const optEmpty = new Option("(기본 모델 사용)", "");
        sel.add(optEmpty);
        for (const m of models) sel.add(new Option(m.displayName || m.id, m.id));
        if (node.model && !models.some((m) => m.id === node.model)) sel.add(new Option(node.model, node.model));
        sel.value = node.model || "";
        sel.onchange = () => {
          if (sel.value) node.model = sel.value;
          else delete node.model;
          compileNow();
        };
        modelLbl.append(sel);
        grid.append(modelLbl);

        addInput("시스템 프롬프트", node.systemPrompt || "", (v) => { node.systemPrompt = v; }, true);
        addInput("프롬프트 템플릿 ({{필드}})", node.promptTemplate || "", (v) => { node.promptTemplate = v; }, true);

        const toolsWrap = document.createElement("div");
        toolsWrap.className = "agent-tools-box";
        const toolsTitle = document.createElement("span");
        toolsTitle.textContent = "Polynomial 도구 (Poly)";
        toolsWrap.append(toolsTitle);
        const toolList = document.createElement("div");
        toolList.className = "agent-tools-list";
        const activeTools = new Set(node.tools || []);
        for (const t of TOOL_CATALOG) {
          const item = document.createElement("label");
          item.className = "agent-tool-check";
          const cb = document.createElement("input");
          cb.type = "checkbox";
          cb.checked = activeTools.has(t.name);
          cb.onchange = () => {
            if (cb.checked) activeTools.add(t.name);
            else activeTools.delete(t.name);
            node.tools = [...activeTools];
            compileNow();
            draw();
          };
          item.append(cb, document.createTextNode(t.name));
          toolList.append(item);
        }
        toolsWrap.append(toolList);
        grid.append(toolsWrap);
      } else if (node.kind === "verifier") {
        const modeLbl = document.createElement("label");
        modeLbl.textContent = "형식 검증 모드";
        const sel = document.createElement("select");
        for (const [val, txt] of [["cat_dsl", ".cat 범주/DB 형식 검증"], ["z3_code", "Z3 분기/종료 분석"], ["required_fields", "필수 출력 필드 검사"]]) {
          sel.add(new Option(txt, val));
        }
        sel.value = node.mode || "required_fields";
        sel.onchange = () => { node.mode = sel.value; compileNow(); draw(); };
        modeLbl.append(sel);
        grid.append(modeLbl);
        addInput("입력 대상 필드", node.sourceField || "source", (v) => { node.sourceField = v; });
      } else if (node.kind === "trace") {
        const iterLbl = document.createElement("label");
        iterLbl.textContent = "최대 루프 횟수 (1~6)";
        const inp = document.createElement("input");
        inp.type = "number";
        inp.min = "1";
        inp.max = "6";
        inp.value = String(node.maxIterations || 3);
        inp.onchange = () => { node.maxIterations = Math.max(1, Math.min(6, Number(inp.value) || 3)); compileNow(); };
        iterLbl.append(inp);
        grid.append(iterLbl);
        addInput("종료 게이트 필드 (boolean)", node.gateField || "verified", (v) => { node.gateField = v; });
      } else if (node.kind === "pullback") {
        addInput("좌측 파이버 키", node.leftKey || "verdict", (v) => { node.leftKey = v; });
        addInput("우측 파이버 키", node.rightKey || "verdict", (v) => { node.rightKey = v; });
      }

      box.append(grid);
    }

    function renderInputForm() {
      const box = $("viz-agents-inputs");
      if (!box) return;
      box.replaceChildren();
      const domFields = compileResult?.dom || inferNodePorts(currentSpec.root).dom;
      const keys = Object.keys(domFields || {});
      if (!keys.length) {
        const p = document.createElement("small");
        p.className = "catdb-note";
        p.textContent = "입력 포트 I (Unit): 추가 입력 없음";
        box.append(p);
        return;
      }
      for (const k of keys) {
        const spec = domFields[k] || {};
        const lbl = document.createElement("label");
        lbl.className = "agent-input-row";
        const span = document.createElement("span");
        span.textContent = `${k} : ${spec.type || "string"}${spec.required !== false ? " *" : ""}`;
        const isLong = String(currentInputs[k] ?? "").length > 48 || String(currentInputs[k] ?? "").includes("\n");
        const el = document.createElement(isLong || k === "goal" || k === "artifact" || k === "code" ? "textarea" : "input");
        if (el.tagName === "TEXTAREA") el.rows = 2;
        else el.type = "text";
        el.value = currentInputs[k] ?? spec.default ?? "";
        el.oninput = () => { currentInputs[k] = el.value; };
        lbl.append(span, el);
        box.append(lbl);
      }
    }

    function renderRunResults() {
      const outBox = $("viz-agents-output");
      const traceBox = $("viz-agents-trace");
      if (!outBox || !traceBox) return;
      outBox.replaceChildren();
      traceBox.replaceChildren();
      if (!runResult) return;

      const summary = document.createElement("div");
      summary.className = "agent-run-summary " + (runResult.ok ? "ok" : "error");
      summary.textContent = runResult.ok
        ? `✓ 완료 (${runResult.mode} · ${runResult.model} · ${runResult.durationMs}ms)`
        : `✕ 오류: ${runResult.error || "실행 실패"}`;
      outBox.append(summary);

      if (runResult.output && typeof runResult.output === "object") {
        if (typeof runResult.output.cat_source === "string" && runResult.output.cat_source.trim()) {
          const openBtn = document.createElement("button");
          openBtn.type = "button";
          openBtn.className = "catdb-btn primary";
          openBtn.textContent = "✎ .cat 파일로 열고 2D 범주 편집기에서 보기";
          openBtn.onclick = async () => {
            if (!host?.ensureDir || !host?.writeOrUpdateFile || !host?.openFile) return;
            const fname = `/agents/${(currentSpec.id || "generated").replace(/[^a-zA-Z0-9_-]/g, "_")}.cat`;
            try {
              await host.ensureDir("/agents");
              await host.writeOrUpdateFile(fname, runResult.output.cat_source);
              await host.openFile(fname);
              $("viz-tab-category")?.click();
              setTimeout(() => $("viz-cat-mode-edit")?.click(), 60);
              statusMsg(`${fname} 파일로 저장하고 2D 편집기로 열었습니다.`);
            } catch (err) {
              statusMsg(err.message, true);
            }
          };
          outBox.append(openBtn);
        }
        const pre = document.createElement("pre");
        pre.className = "agent-output-pre";
        pre.textContent = JSON.stringify(runResult.output, null, 2);
        outBox.append(pre);
      }

      for (const item of runResult.trace || []) {
        const card = document.createElement("div");
        card.className = `agent-trace-card status-${item.status || "ok"}`;
        const head = document.createElement("div");
        head.className = "agent-trace-head";
        const iterTxt = item.iteration ? ` · #${item.iteration}` : "";
        head.innerHTML = "";
        const b1 = document.createElement("span");
        b1.className = "agent-kind-pill";
        b1.textContent = `${item.kind}${iterTxt}`;
        const st = document.createElement("strong");
        st.textContent = item.label || item.nodeId;
        const meta = document.createElement("small");
        meta.textContent = `${item.status || "ok"} · ${item.durationMs ?? 0}ms`;
        head.append(b1, st, meta);
        card.append(head);

        if (item.toolCalls?.length) {
          for (const tc of item.toolCalls) {
            const tline = document.createElement("div");
            tline.className = "agent-trace-tool";
            tline.textContent = `Poly[${tc.tool}] → ${tc.result?.ok === false ? "✕ " + (tc.result?.error || "오류") : "✓ OK"}`;
            card.append(tline);
          }
        }
        if (item.error) {
          const errP = document.createElement("div");
          errP.className = "agent-trace-err";
          errP.textContent = item.error;
          card.append(errP);
        } else if (item.output) {
          const pre = document.createElement("pre");
          pre.textContent = JSON.stringify(item.output, null, 2);
          card.append(pre);
        }
        traceBox.append(card);
      }
    }

    async function executeNow({ dryRun }) {
      if (!host || running) return;
      running = true;
      runtimeStatus = new Map();
      statusMsg(dryRun ? "⚡ 시뮬레이션 실행 중…" : "▶ Google Gemini API 실행 중…");
      draw();
      try {
        const model = $("viz-agents-model-select")?.value || agentConfig.defaultModel || "gemini-flash-latest";
        const res = await host.api("agents/run", {
          spec: currentSpec,
          inputs: currentInputs,
          model,
          dryRun: Boolean(dryRun),
        });
        runResult = res;
        for (const item of res.trace || []) {
          runtimeStatus.set(item.nodeId, item);
        }
        if (res.compiled) {
          compileResult = res.compiled;
          renderCertificates();
        }
        renderRunResults();
        draw();
        statusMsg(res.ok ? `✓ 오케스트레이션 완료 (${res.durationMs}ms)` : `✕ 실행 오류: ${res.error}`, !res.ok);
      } catch (err) {
        statusMsg(err.message, true);
      } finally {
        running = false;
      }
    }

    function applyMutation(action) {
      currentSpec = mutateWorkflow(currentSpec, action);
      customPositions = {};
      runtimeStatus = new Map();
      renderInspector();
      compileNow();
      fitView();
    }

    function renderWorkflowSelector() {
      const sel = $("viz-agents-select");
      if (!sel) return;
      const curVal = sel.value || currentSpec.id;
      sel.replaceChildren();
      const gPreset = document.createElement("optgroup");
      gPreset.label = "범주론 프리셋 템플릿";
      for (const p of presets) gPreset.append(new Option(p.name, `preset:${p.id}`));
      sel.append(gPreset);
      if (savedWorkflows.length) {
        const gSaved = document.createElement("optgroup");
        gSaved.label = "저장된 워크플로우";
        for (const w of savedWorkflows) gSaved.append(new Option(`★ ${w.name}`, `saved:${w.id}`));
        sel.append(gSaved);
      }
      if ([...sel.options].some((o) => o.value === curVal)) sel.value = curVal;
      else if (sel.options[0]) sel.value = sel.options[0].value;
      const delBtn = $("viz-agents-delete");
      if (delBtn) delBtn.hidden = !sel.value.startsWith("saved:");
    }

    function updateConfigUI() {
      const badge = $("viz-agents-key-badge");
      if (badge) {
        if (agentConfig.hasAccountKey) {
          badge.textContent = `🔑 계정 키 (${agentConfig.keyHint || "저장됨"})`;
          badge.className = "agent-key-badge ok";
        } else if (agentConfig.hasEnvKey) {
          badge.textContent = "🔑 환경변수 키";
          badge.className = "agent-key-badge ok";
        } else {
          badge.textContent = "⚠ API 키 미설정";
          badge.className = "agent-key-badge warn";
        }
      }
      const msel = $("viz-agents-model-select");
      if (msel) {
        const chosen = agentConfig.defaultModel || "gemini-flash-latest";
        msel.replaceChildren();
        for (const m of models) msel.add(new Option(m.displayName || m.id, m.id));
        if (!models.some((m) => m.id === chosen)) msel.add(new Option(chosen, chosen));
        msel.value = chosen;
      }
    }

    async function loadInitialData() {
      if (!host) return;
      try {
        const [cfgRes, wfRes] = await Promise.all([
          host.api("agents/config"),
          host.api("agents/workflows"),
        ]);
        if (cfgRes?.config) agentConfig = cfgRes.config;
        if (Array.isArray(cfgRes?.curatedModels) && cfgRes.curatedModels.length) models = cfgRes.curatedModels;
        if (Array.isArray(wfRes?.presets) && wfRes.presets.length) presets = wfRes.presets;
        if (Array.isArray(wfRes?.saved)) savedWorkflows = wfRes.saved;
        updateConfigUI();
        renderWorkflowSelector();
      } catch {
        // Offline / pre-auth render falls back cleanly to DEFAULT_PRESETS
        updateConfigUI();
        renderWorkflowSelector();
      }
      renderInspector();
      compileNow();
      fitView();
    }

    function mount(hostCallbacks) {
      host = hostCallbacks;
      if (mounted) return;
      mounted = true;

      const canvas = $("viz-agents-canvas");
      if (!canvas) return;

      $("viz-agents-select")?.addEventListener("change", (e) => {
        const v = e.target.value;
        customPositions = {};
        runtimeStatus = new Map();
        runResult = null;
        if (v.startsWith("saved:")) {
          const found = savedWorkflows.find((w) => w.id === v.slice(6));
          if (found) {
            currentSpec = deepClone(found.spec);
            currentInputs = {};
          }
        } else {
          const id = v.replace(/^preset:/, "");
          const p = presets.find((x) => x.id === id) || presets[0];
          if (p) {
            currentSpec = deepClone(p.spec);
            currentInputs = deepClone(p.sampleInput || {});
          }
        }
        selectedId = null;
        const delBtn = $("viz-agents-delete");
        if (delBtn) delBtn.hidden = !v.startsWith("saved:");
        renderInspector();
        compileNow();
        renderRunResults();
        fitView();
      });

      $("viz-agents-compile")?.addEventListener("click", () => compileNow());
      $("viz-agents-run")?.addEventListener("click", () => executeNow({ dryRun: false }));
      $("viz-agents-dryrun")?.addEventListener("click", () => executeNow({ dryRun: true }));

      $("viz-agents-save")?.addEventListener("click", async () => {
        if (!host) return;
        const name = prompt("저장할 워크플로우 이름을 입력하세요.", currentSpec.name || "내 에이전트 파이프라인");
        if (!name || !name.trim()) return;
        try {
          const res = await host.api("agents/workflows", {
            id: currentSpec.id && savedWorkflows.some((w) => w.id === currentSpec.id) ? currentSpec.id : undefined,
            name: name.trim(),
            spec: { ...currentSpec, name: name.trim() },
          });
          if (res?.workflow) {
            savedWorkflows = [res.workflow, ...savedWorkflows.filter((w) => w.id !== res.workflow.id)];
            currentSpec = deepClone(res.workflow.spec);
            currentSpec.id = res.workflow.id;
            renderWorkflowSelector();
            $("viz-agents-select").value = `saved:${res.workflow.id}`;
            $("viz-agents-delete").hidden = false;
            statusMsg(`✓ '${res.workflow.name}' 저장 완료`);
          }
        } catch (err) {
          statusMsg(err.message, true);
        }
      });

      $("viz-agents-delete")?.addEventListener("click", async () => {
        const val = $("viz-agents-select")?.value || "";
        if (!val.startsWith("saved:") || !host) return;
        const wfId = val.slice(6);
        if (!confirm("저장된 워크플로우를 삭제할까요?")) return;
        try {
          await host.api("agents/workflows/delete", { id: wfId });
          savedWorkflows = savedWorkflows.filter((w) => w.id !== wfId);
          renderWorkflowSelector();
          $("viz-agents-select")?.dispatchEvent(new Event("change"));
          statusMsg("워크플로우를 삭제했습니다.");
        } catch (err) {
          statusMsg(err.message, true);
        }
      });

      // Combinator toolbar buttons
      $("viz-agents-add-agent")?.addEventListener("click", () => applyMutation({ type: "addAgent", targetId: selectedId }));
      $("viz-agents-add-verifier")?.addEventListener("click", () => applyMutation({ type: "addVerifier", targetId: selectedId }));
      $("viz-agents-wrap-parallel")?.addEventListener("click", () => applyMutation({ type: "wrapParallel", targetId: selectedId }));
      $("viz-agents-wrap-trace")?.addEventListener("click", () => applyMutation({ type: "wrapTrace", targetId: selectedId }));
      $("viz-agents-wrap-lens")?.addEventListener("click", () => applyMutation({ type: "wrapLens", targetId: selectedId }));
      $("viz-agents-del-node")?.addEventListener("click", () => applyMutation({ type: "deleteNode", targetId: selectedId }));

      $("viz-agents-zoom-in")?.addEventListener("click", () => { zoom = Math.min(2.2, zoom * 1.15); draw(); });
      $("viz-agents-zoom-out")?.addEventListener("click", () => { zoom = Math.max(0.35, zoom / 1.15); draw(); });
      $("viz-agents-fit")?.addEventListener("click", () => fitView());

      // API Key & Model configuration
      $("viz-agents-key-toggle")?.addEventListener("click", () => {
        keyPanelOpen = !keyPanelOpen;
        const bar = $("viz-agents-key-bar");
        if (bar) bar.hidden = !keyPanelOpen;
      });
      $("viz-agents-key-save")?.addEventListener("click", async () => {
        if (!host) return;
        const keyInput = $("viz-agents-key-input");
        const modelSel = $("viz-agents-model-select");
        try {
          const res = await host.api("agents/config", {
            apiKey: keyInput?.value || "",
            defaultModel: modelSel?.value || "gemini-flash-latest",
          });
          if (res?.config) agentConfig = res.config;
          if (keyInput) keyInput.value = "";
          updateConfigUI();
          statusMsg("✓ Google Gemini API 키가 암호화되어 저장되었습니다.");
        } catch (err) {
          statusMsg(err.message, true);
        }
      });
      $("viz-agents-key-clear")?.addEventListener("click", async () => {
        if (!host) return;
        try {
          const res = await host.api("agents/config", { clearKey: true });
          if (res?.config) agentConfig = res.config;
          updateConfigUI();
          statusMsg("계정 API 키를 삭제했습니다.");
        } catch (err) {
          statusMsg(err.message, true);
        }
      });
      $("viz-agents-model-refresh")?.addEventListener("click", async () => {
        if (!host) return;
        try {
          const res = await host.api("agents/models");
          if (Array.isArray(res?.models) && res.models.length) models = res.models;
          updateConfigUI();
          statusMsg(`모델 목록 ${models.length}개를 불러왔습니다.`);
        } catch (err) {
          statusMsg(err.message, true);
        }
      });
      $("viz-agents-model-select")?.addEventListener("change", async (e) => {
        agentConfig.defaultModel = e.target.value;
        if (host) {
          host.api("agents/config", { defaultModel: e.target.value }).catch(() => {});
        }
      });

      // Mouse interaction on 2D string diagram canvas
      canvas.addEventListener("mousedown", (e) => {
        canvas.focus();
        const [wx, wy] = canvasToWorld(e.clientX, e.clientY);
        const diag = layout();
        const hit = hitTestDiagram(diag, wx, wy);
        if (hit && (hit.type === "box" || hit.type === "frame")) {
          selectedId = hit.id;
          renderInspector();
          draw();
          if (hit.type === "box") {
            dragState = { mode: "box", id: hit.id, startWX: wx, startWY: wy, origX: hit.item.x, origY: hit.item.y };
            return;
          }
        }
        dragState = { mode: "pan", startX: e.clientX, startY: e.clientY, origPanX: panX, origPanY: panY };
      });
      window.addEventListener("mousemove", (e) => {
        if (!dragState) return;
        if (dragState.mode === "pan") {
          panX = dragState.origPanX + (e.clientX - dragState.startX);
          panY = dragState.origPanY + (e.clientY - dragState.startY);
          draw();
        } else if (dragState.mode === "box") {
          const [wx, wy] = canvasToWorld(e.clientX, e.clientY);
          customPositions[dragState.id] = {
            x: dragState.origX + (wx - dragState.startWX),
            y: dragState.origY + (wy - dragState.startWY),
          };
          draw();
        }
      });
      window.addEventListener("mouseup", () => { dragState = null; });
      canvas.addEventListener("mousemove", (e) => {
        if (dragState) return;
        const [wx, wy] = canvasToWorld(e.clientX, e.clientY);
        const hit = hitTestDiagram(layout(), wx, wy);
        const nextHover = hit ? hit.id : null;
        if (nextHover !== hoveredId) {
          hoveredId = nextHover;
          draw();
        }
      });
      canvas.addEventListener("wheel", (e) => {
        e.preventDefault();
        const factor = e.deltaY < 0 ? 1.1 : 0.91;
        zoom = Math.max(0.35, Math.min(2.2, zoom * factor));
        draw();
      }, { passive: false });

      // Keyboard shortcuts on focused canvas
      canvas.addEventListener("keydown", (e) => {
        const k = e.key.toLowerCase();
        if (k === "a") { e.preventDefault(); applyMutation({ type: "addAgent", targetId: selectedId }); }
        else if (k === "v") { e.preventDefault(); applyMutation({ type: "addVerifier", targetId: selectedId }); }
        else if (k === "p") { e.preventDefault(); applyMutation({ type: "wrapParallel", targetId: selectedId }); }
        else if (k === "t") { e.preventDefault(); applyMutation({ type: "wrapTrace", targetId: selectedId }); }
        else if (k === "l") { e.preventDefault(); applyMutation({ type: "wrapLens", targetId: selectedId }); }
        else if (e.key === "Delete" || e.key === "Backspace") { e.preventDefault(); applyMutation({ type: "deleteNode", targetId: selectedId }); }
        else if (e.key === "0") { e.preventDefault(); fitView(); }
        else if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); executeNow({ dryRun: false }); }
        else if (e.key === "Enter") { e.preventDefault(); compileNow(); }
      });

      if (typeof ResizeObserver !== "undefined") {
        new ResizeObserver(() => draw()).observe(canvas);
      }
      renderWorkflowSelector();
      renderInspector();
      renderInputForm();
      updateConfigUI();
      loadInitialData();
    }

    function shown() {
      loadInitialData();
      setTimeout(() => fitView(), 20);
    }

    return {
      mount,
      shown,
      draw,
      fitView,
    };
  }

  const exported = {
    TOOL_CATALOG,
    DEFAULT_MODELS,
    DEFAULT_PRESETS,
    checkPortCompatibility,
    inferNodePorts,
    layoutWiringDiagram,
    hitTestDiagram,
    mutateWorkflow,
    ...(typeof window !== "undefined" ? createBrowserController() : {}),
  };

  if (typeof module !== "undefined" && module.exports) {
    module.exports = exported;
  }
  if (typeof root !== "undefined") {
    root.QNBAgents = exported;
  }
})(typeof window !== "undefined" ? window : globalThis);
