"use strict";

/* 2D interactive Category / Schema / Functor editor for `.cat` files and Category notebook cells.
 * Works in both the browser (window.QNBCatEdit) and Node.js tests (module.exports). */
((root) => {
  const TYPES = ["String", "Int", "Float", "Bool"];
  const BLOCK_KEYWORDS = new Set(["schema", "instance", "mapping", "database", "drop", "migrate"]);
  const IDENT_RE = /^[A-Za-z_][A-Za-z0-9_']*$/;
  const DB_NAME_RE = /^[a-z][a-z0-9_]{0,23}$/;
  const RESERVED = new Set(["id", "inv", ...TYPES]);

  function stripComment(text) {
    let quoted = false;
    let escaped = false;
    for (let i = 0; i < text.length; i++) {
      const ch = text[i];
      if (quoted) {
        if (escaped) escaped = false;
        else if (ch === "\\") escaped = true;
        else if (ch === '"') quoted = false;
      } else if (ch === '"') {
        quoted = true;
      } else if (ch === "-" && text.startsWith("--", i)) {
        return text.slice(0, i).trimEnd();
      }
    }
    return text.trimEnd();
  }

  function splitBlocks(lines) {
    const blocks = [];
    const consumed = new Set();
    let inComment = false;
    let current = null;
    for (let i = 0; i < lines.length; i++) {
      const lineNo = i + 1;
      const raw = lines[i];
      const stripped = raw.trim();
      if (inComment) {
        if (stripped.includes("-/")) inComment = false;
        continue;
      }
      if (stripped.startsWith("/-")) {
        if (!stripped.slice(2).includes("-/")) inComment = true;
        continue;
      }
      const code = stripComment(raw);
      if (!code.trim()) continue;
      const indent = code.length - code.trimStart().length;
      if (current && indent > current.indent) {
        current.body.push({ line: lineNo, text: code.trim() });
        current.endLine = lineNo;
        consumed.add(lineNo);
        continue;
      }
      current = null;
      const word = code.trim().split(/\s+/, 1)[0];
      if (BLOCK_KEYWORDS.has(word)) {
        current = { word, line: lineNo, endLine: lineNo, indent, header: code.trim(), body: [] };
        blocks.push(current);
      }
    }
    return { blocks, consumed };
  }

  function parsePathTokens(expr) {
    const s = String(expr || "").trim();
    if (!s) return [];
    const idMatch = s.match(/^id\s*(?:\(\s*([A-Za-z_][A-Za-z0-9_']*)\s*\)|\s+([A-Za-z_][A-Za-z0-9_']*))$/);
    if (idMatch) return [];
    // Split on composition operators `∘` or `.` outside parentheses.
    const parts = s.split(/[∘.]/).map((p) => p.trim()).filter(Boolean);
    if (!parts.length) return [];
    // Filter out `id(...)` inside a composite and reverse to traversal order (first applied first).
    const steps = [];
    for (let i = parts.length - 1; i >= 0; i--) {
      const p = parts[i].replace(/^\(|\)$/g, "").trim();
      if (!p || /^id(?:\(|\s|$)/.test(p)) continue;
      steps.push(p);
    }
    return steps;
  }

  function buildPathExpr(steps, startEntity) {
    if (!steps || !steps.length) return startEntity ? `id(${startEntity})` : "id";
    return steps.slice().reverse().join(" ∘ ");
  }

  function parseIdEntity(expr) {
    const m = String(expr || "").trim().match(/^id\s*(?:\(\s*([A-Za-z_][A-Za-z0-9_']*)\s*\)|\s+([A-Za-z_][A-Za-z0-9_']*))$/);
    return m ? (m[1] || m[2]) : null;
  }

  function pathEndpoints(schema, expr) {
    const s = String(expr || "").trim();
    if (!s) return { valid: false, error: "경로가 비어 있습니다." };
    const idEnt = parseIdEntity(s);
    if (idEnt) {
      if (!schema.entities.includes(idEnt)) {
        return { valid: false, error: `\`${idEnt}\`는 스키마 \`${schema.name}\`의 대상이 아닙니다.` };
      }
      return { valid: true, path: [], dom: idEnt, cod: idEnt, endsWithAttr: false };
    }
    const rawParts = s.split(/[∘.]/).map((p) => p.trim());
    if (rawParts.some((p) => !p)) return { valid: false, error: "빈 합성 구간이 있습니다." };
    const steps = [];
    for (let i = rawParts.length - 1; i >= 0; i--) {
      const part = rawParts[i].replace(/^\(|\)$/g, "").trim();
      const innerId = parseIdEntity(part);
      if (innerId) {
        if (!schema.entities.includes(innerId)) {
          return { valid: false, error: `\`${innerId}\`는 스키마 \`${schema.name}\`의 대상이 아닙니다.` };
        }
        continue;
      }
      steps.push(part);
    }
    if (!steps.length) return { valid: false, error: "경로에 사상이 없습니다." };
    const fkMap = new Map(schema.fks.map((f) => [f.name, f]));
    const attrMap = new Map(schema.attrs.map((a) => [a.name, a]));
    let dom = null;
    let cur = null;
    let endsWithAttr = false;
    for (let i = 0; i < steps.length; i++) {
      const step = steps[i];
      const fk = fkMap.get(step);
      const attr = attrMap.get(step);
      if (fk) {
        if (endsWithAttr) return { valid: false, error: `속성 뒤에 외래 키 \`${step}\`를 합성할 수 없습니다.` };
        if (dom === null) { dom = fk.src; cur = fk.dst; }
        else if (cur !== fk.src) {
          return { valid: false, error: `\`${step}\`의 출발(${fk.src})이 이전 도착(${cur})과 다릅니다.` };
        } else {
          cur = fk.dst;
        }
      } else if (attr) {
        if (i !== steps.length - 1) return { valid: false, error: `속성 \`${step}\`는 경로의 마지막(맨 왼쪽)에만 올 수 있습니다.` };
        if (dom === null) { dom = attr.src; cur = attr.type; }
        else if (cur !== attr.src) {
          return { valid: false, error: `\`${step}\`의 출발(${attr.src})이 이전 도착(${cur})과 다릅니다.` };
        } else {
          cur = attr.type;
        }
        endsWithAttr = true;
      } else {
        return { valid: false, error: `선언되지 않은 사상/속성 \`${step}\`입니다.` };
      }
    }
    return { valid: true, path: steps, dom, cod: cur, endsWithAttr };
  }

  function validateEquation(schema, lhsText, rhsText) {
    const l = pathEndpoints(schema, lhsText);
    if (!l.valid) return { valid: false, error: `좌변: ${l.error}` };
    const r = pathEndpoints(schema, rhsText);
    if (!r.valid) return { valid: false, error: `우변: ${r.error}` };
    if (l.dom !== r.dom || l.cod !== r.cod) {
      return { valid: false, error: `양변의 타입이 다릅니다: ${l.dom} → ${l.cod} ≠ ${r.dom} → ${r.cod}` };
    }
    if (TYPES.includes(l.dom)) return { valid: false, error: "경로 등식은 entity에서 출발해야 합니다." };
    return { valid: true, entity: l.dom, cod: l.cod, lhs: l.path, rhs: r.path };
  }

  function composableArrows(schema, currentEntity, { allowAttr = true } = {}) {
    if (!schema || !currentEntity || TYPES.includes(currentEntity)) return [];
    const out = [];
    for (const fk of schema.fks) {
      if (fk.src === currentEntity) out.push({ kind: "fk", name: fk.name, src: fk.src, dst: fk.dst });
    }
    if (allowAttr) {
      for (const attr of schema.attrs) {
        if (attr.src === currentEntity) out.push({ kind: "attr", name: attr.name, src: attr.src, dst: attr.type });
      }
    }
    return out;
  }

  function parseSource(text) {
    const lines = String(text ?? "").replace(/\r\n/g, "\n").split("\n");
    const { blocks } = splitBlocks(lines);
    const databases = [];
    const schemas = [];
    const mappings = [];
    const instances = [];
    const migrations = [];

    for (const b of blocks) {
      if (b.word === "database") {
        const names = b.header.slice("database".length).trim().split(/[\s,]+/).filter(Boolean);
        for (const name of names) databases.push({ name, line: b.line, endLine: b.endLine });
      } else if (b.word === "schema") {
        const m = b.header.match(/^schema\s+([A-Za-z_][A-Za-z0-9_']*)\s*(?:where|:)?$/);
        if (!m) continue;
        const schema = {
          name: m[1], line: b.line, endLine: b.endLine,
          entities: [], entityLines: {}, fks: [], attrs: [], equations: [],
        };
        for (const item of b.body) {
          const sp = item.text.indexOf(" ");
          const kw = sp < 0 ? item.text : item.text.slice(0, sp);
          const rest = sp < 0 ? "" : item.text.slice(sp + 1).trim();
          if (kw === "entity" || kw === "entities") {
            for (const n of rest.split(/[\s,]+/).filter(Boolean)) {
              if (!schema.entities.includes(n)) schema.entities.push(n);
              schema.entityLines[n] = item.line;
            }
          } else if (kw === "fk" || kw === "foreign_key") {
            const m2 = rest.match(/^(.+?)\s*:\s*([A-Za-z_][A-Za-z0-9_']*)\s*(?:->|→)\s*([A-Za-z_][A-Za-z0-9_']*)$/);
            if (m2) {
              for (const n of m2[1].split(",").map((x) => x.trim()).filter(Boolean)) {
                schema.fks.push({ name: n, src: m2[2], dst: m2[3], line: item.line });
              }
            }
          } else if (kw === "attr" || kw === "attribute") {
            const m2 = rest.match(/^(.+?)\s*:\s*([A-Za-z_][A-Za-z0-9_']*)\s*(?:->|→)\s*([A-Za-z_][A-Za-z0-9_']*)$/);
            if (m2) {
              for (const n of m2[1].split(",").map((x) => x.trim()).filter(Boolean)) {
                schema.attrs.push({ name: n, src: m2[2], type: m2[3], line: item.line });
              }
            }
          } else if (kw === "eq" || kw === "path_eq" || kw === "equation") {
            const m2 = rest.match(/^([A-Za-z_][A-Za-z0-9_']*)\s*:\s*(.+)$/);
            const eqName = m2 ? m2[1] : `eq${schema.equations.length + 1}`;
            const eqText = (m2 ? m2[2] : rest).trim();
            if (eqText.includes("=")) {
              const eqAt = eqText.indexOf("=");
              const lhsText = eqText.slice(0, eqAt).trim();
              const rhsText = eqText.slice(eqAt + 1).trim();
              const ep = pathEndpoints(schema, lhsText);
              const epR = pathEndpoints(schema, rhsText);
              schema.equations.push({
                name: eqName,
                entity: (ep.valid ? ep.dom : null) || (epR.valid ? epR.dom : null) || schema.entities[0] || "",
                lhs: ep.valid ? ep.path : parsePathTokens(lhsText),
                rhs: epR.valid ? epR.path : parsePathTokens(rhsText),
                lhsText,
                rhsText,
                text: eqText,
                line: item.line,
              });
            }
          }
        }
        schemas.push(schema);
      } else if (b.word === "mapping") {
        const m = b.header.match(/^mapping\s+([A-Za-z_][A-Za-z0-9_']*)\s*:\s*([A-Za-z_][A-Za-z0-9_']*)\s*(?:->|→)\s*([A-Za-z_][A-Za-z0-9_']*)\s*(?:where)?$/);
        if (!m) continue;
        const mp = {
          name: m[1], source: m[2], target: m[3], line: b.line, endLine: b.endLine,
          entities: [], fks: [], attrs: [],
        };
        for (const item of b.body) {
          const m2 = item.text.match(/^(entity|fk|attr)\s+([A-Za-z_][A-Za-z0-9_']*)\s*(?:->|→|↦|=)\s*(.+)$/);
          if (!m2) continue;
          const [, kind, key, val] = m2;
          if (kind === "entity") mp.entities.push({ src: key, dst: val.trim(), line: item.line });
          else if (kind === "fk") mp.fks.push({ name: key, expr: val.trim(), line: item.line });
          else mp.attrs.push({ name: key, expr: val.trim(), line: item.line });
        }
        mappings.push(mp);
      } else if (b.word === "instance") {
        const m = b.header.match(/^instance\s+([A-Za-z_][A-Za-z0-9_']*)\s*:\s*([A-Za-z_][A-Za-z0-9_']*)(.*)$/);
        if (!m) continue;
        let rest = m[3].trim();
        let db = null;
        const tm = rest.match(/(?:^|\s)in\s+([A-Za-z_][A-Za-z0-9_']*)$/);
        if (tm) {
          db = tm[1];
          rest = rest.slice(0, tm.index).trim();
        }
        const isLiteral = rest === "" || rest === "where";
        const rows = [];
        if (isLiteral) {
          for (const item of b.body) {
            const rm = item.text.match(/^([A-Za-z_][A-Za-z0-9_']*)\s+("(?:[^"\\]|\\.)*"|\S+)(.*)$/);
            if (rm) rows.push({ entity: rm[1], id: rm[2], rest: rm[3], line: item.line });
          }
        }
        instances.push({
          name: m[1], schema: m[2], database: db, opExpr: rest, isLiteral,
          line: b.line, endLine: b.endLine, rows,
        });
      } else if (b.word === "migrate") {
        migrations.push({ header: b.header, line: b.line, endLine: b.endLine });
      }
    }
    for (const sc of schemas) sc.kind = "schema";
    const general = parseGeneralCategories(lines);
    const frames = [...schemas, ...general.categories];

    return {
      lines, blocks, databases, schemas, mappings, instances, migrations,
      categories: general.categories, functors: general.functors, frames,
    };
  }

  // ---- general categories: top-level `category` / `object` / `morphism` / `functor` / `axiom` lines

  const OBJ_TOKEN = /^[A-Za-z_][A-Za-z0-9_']*$/;

  function topLevelLines(lines) {
    const { blocks, consumed } = splitBlocks(lines);
    const inBlock = new Set(consumed);
    for (const b of blocks) inBlock.add(b.line);
    const out = [];
    let inComment = false;
    for (let i = 0; i < lines.length; i++) {
      const lineNo = i + 1;
      const stripped = lines[i].trim();
      if (inComment) { if (stripped.includes("-/")) inComment = false; continue; }
      if (stripped.startsWith("/-")) { if (!stripped.slice(2).includes("-/")) inComment = true; continue; }
      if (inBlock.has(lineNo)) continue;
      const code = stripComment(lines[i]).trim();
      if (!code) continue;
      out.push({ line: lineNo, text: code, indented: /^\s/.test(lines[i]) });
    }
    return out;
  }

  function splitNames(text) {
    return text.split(/[\s,]+/).map((x) => x.trim()).filter(Boolean);
  }

  function parseGeneralCategories(lines) {
    const categories = [];
    const byName = new Map();
    const objectCat = new Map();
    const functors = [];
    const ensure = (name, line) => {
      if (!byName.has(name)) {
        const fr = {
          kind: "category", name, line, endLine: line, declLines: [], entities: [], entityLines: {},
          derived: new Set(), fks: [], attrs: [], equations: [],
        };
        byName.set(name, fr);
        categories.push(fr);
      }
      return byName.get(name);
    };
    const touch = (fr, line) => { fr.lastLine = Math.max(fr.lastLine || fr.line, line); };
    const current = () => categories[categories.length - 1] || ensure("C", 0);
    const nodeFor = (fr, objText) => {
      const t = objText.trim();
      if (!fr.entities.includes(t)) {
        fr.entities.push(t);
        if (!OBJ_TOKEN.test(t) || !objectCat.has(t)) fr.derived.add(t);
      }
      return t;
    };
    for (const item of topLevelLines(lines)) {
      if (item.indented) continue;   // proof tactics
      const t = item.text;
      let m;
      if ((m = t.match(/^category\s+(.+)$/))) {
        for (const n of splitNames(m[1])) { const fr = ensure(n, item.line); fr.declLines.push(item.line); touch(fr, item.line); }
      } else if ((m = t.match(/^objects?\s+(.+)$/))) {
        let body = m[1];
        let fr;
        const at = body.lastIndexOf(":");
        if (at >= 0) { fr = ensure(body.slice(at + 1).trim(), item.line); body = body.slice(0, at); } else fr = current();
        for (const n of splitNames(body)) {
          objectCat.set(n, fr.name);
          fr.derived.delete(n);
          if (!fr.entities.includes(n)) fr.entities.push(n);
          fr.entityLines[n] = item.line;
        }
        touch(fr, item.line);
      } else if ((m = t.match(/^(?:morphism|hom)\s+(.+?)\s*:\s*(.+?)\s*(?:->|→)\s*(.+?)(?:\s+in\s+([A-Za-z_][A-Za-z0-9_']*))?$/))) {
        const names = splitNames(m[1]);
        const dom = m[2].trim();
        const cod = m[3].trim();
        const fr = m[4] ? ensure(m[4], item.line) : (objectCat.has(dom) ? byName.get(objectCat.get(dom)) : objectCat.has(cod) ? byName.get(objectCat.get(cod)) : current());
        nodeFor(fr, dom);
        nodeFor(fr, cod);
        for (const n of names) fr.fks.push({ name: n, src: dom, dst: cod, line: item.line, shared: names.length > 1 });
        touch(fr, item.line);
      } else if ((m = t.match(/^functor\s+([A-Za-z_][A-Za-z0-9_']*)\s*:\s*([A-Za-z_][A-Za-z0-9_']*)\s*(?:->|→)\s*([A-Za-z_][A-Za-z0-9_']*)$/))) {
        ensure(m[2], item.line);
        ensure(m[3], item.line);
        functors.push({ name: m[1], source: m[2], target: m[3], line: item.line, endLine: item.line, functor: true, entities: [], fks: [], attrs: [] });
      } else if ((m = t.match(/^axiom\s+([A-Za-z_][A-Za-z0-9_']*)\s*:\s*(.+?)\s*=\s*(.+)$/))) {
        const lhsText = m[2].trim();
        const rhsText = m[3].trim();
        const tokens = [...lhsText.matchAll(/[A-Za-z_][A-Za-z0-9_']*/g)].map((x) => x[0]);
        const fr = categories.find((c) => c.fks.some((f) => tokens.includes(f.name))) || current();
        fr.equations.push({ name: m[1], lhsText, rhsText, text: `${lhsText} = ${rhsText}`, line: item.line,
          lhs: parsePathTokens(lhsText), rhs: parsePathTokens(rhsText), entity: "" });
        touch(fr, item.line);
      }
    }
    for (const fr of categories) {
      // Unify compound nodes that are really declared objects of this category.
      for (const d of [...fr.derived]) if (objectCat.get(d) === fr.name) fr.derived.delete(d);
      fr.lastLine = fr.lastLine || fr.line;
    }
    return { categories: categories.filter((c) => c.line > 0 || c.entities.length), functors };
  }

  function schemaToLines(schema) {
    const out = [`schema ${schema.name}`];
    if (schema.entities.length) out.push(`  entity ${schema.entities.join(", ")}`);
    for (const fk of schema.fks) out.push(`  fk ${fk.name} : ${fk.src} -> ${fk.dst}`);
    for (const attr of schema.attrs) out.push(`  attr ${attr.name} : ${attr.src} -> ${attr.type}`);
    for (const eq of schema.equations) out.push(`  eq ${eq.name} : ${eq.lhsText} = ${eq.rhsText}`);
    return out;
  }

  function mappingToLines(mp) {
    const out = [`mapping ${mp.name} : ${mp.source} -> ${mp.target}`];
    for (const e of mp.entities) out.push(`  entity ${e.src} -> ${e.dst}`);
    for (const f of mp.fks) out.push(`  fk ${f.name} -> ${f.expr}`);
    for (const a of mp.attrs) out.push(`  attr ${a.name} -> ${a.expr}`);
    return out;
  }

  function schemaFromJson(defn) {
    const eqs = (defn.equations || []).map((eq) => ({
      name: eq.name,
      entity: eq.entity,
      lhs: eq.lhs || [],
      rhs: eq.rhs || [],
      lhsText: eq.text ? eq.text.split("=")[0].trim() : buildPathExpr(eq.lhs || [], eq.entity),
      rhsText: eq.text ? eq.text.split("=").slice(1).join("=").trim() : buildPathExpr(eq.rhs || [], eq.entity),
    }));
    return {
      name: defn.name,
      entities: [...(defn.entities || [])],
      fks: Object.entries(defn.fks || {}).map(([name, [src, dst]]) => ({ name, src, dst })),
      attrs: Object.entries(defn.attrs || {}).map(([name, [src, type]]) => ({ name, src, type })),
      equations: eqs,
    };
  }

  function replaceLines(lines, startLine, endLine, newLines) {
    const copy = lines.slice();
    copy.splice(startLine - 1, endLine - startLine + 1, ...newLines);
    return copy.join("\n");
  }

  function appendLines(lines, newLines) {
    const copy = lines.slice();
    while (copy.length && copy[copy.length - 1].trim() === "") copy.pop();
    if (copy.length) copy.push("");
    copy.push(...newLines, "");
    return copy.join("\n");
  }

  function insertLinesAfter(lines, afterLine, newLines) {
    if (!afterLine || afterLine < 1) return appendLines(lines, newLines);
    const copy = lines.slice();
    copy.splice(afterLine, 0, "", ...newLines);
    return copy.join("\n");
  }

  function freshName(base, used) {
    if (!used.has(base)) return base;
    let i = 2;
    while (used.has(`${base}${i}`)) i++;
    return `${base}${i}`;
  }

  function schemaUsedNames(schema) {
    return new Set([
      ...schema.entities,
      ...schema.fks.map((f) => f.name),
      ...schema.attrs.map((a) => a.name),
      ...schema.equations.map((e) => e.name),
      ...RESERVED,
    ]);
  }

  function checkIdent(name, kind, used) {
    if (!IDENT_RE.test(name)) return `\`${name}\`은(는) 올바른 ${kind} 식별자가 아닙니다.`;
    if (RESERVED.has(name)) return `\`${name}\`은(는) 예약어라 ${kind} 이름으로 쓸 수 없습니다.`;
    if (used && used.has(name)) return `이름 \`${name}\`이(가) 이미 사용 중입니다.`;
    return null;
  }

  function replaceIdentInExpr(expr, oldName, newName) {
    const escaped = oldName.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    return expr.replace(new RegExp(`(?<![A-Za-z0-9_'])${escaped}(?![A-Za-z0-9_'])`, "g"), newName);
  }

  function effectiveMappingEntities(mp, srcSchema, tgtSchema) {
    const map = new Map();
    for (const e of mp.entities) map.set(e.src, e.dst);
    for (const ent of srcSchema.entities) {
      if (!map.has(ent) && tgtSchema.entities.includes(ent)) map.set(ent, ent);
    }
    return map;
  }

  function validateMappingPath(mp, srcSchema, tgtSchema, kind, key, expr) {
    const entMap = effectiveMappingEntities(mp, srcSchema, tgtSchema);
    const item = kind === "fk"
      ? srcSchema.fks.find((f) => f.name === key)
      : srcSchema.attrs.find((a) => a.name === key);
    if (!item) return { valid: false, error: `원본 스키마에 \`${key}\`가 없습니다.` };
    const wantDom = entMap.get(item.src);
    const wantCod = kind === "fk" ? entMap.get(item.dst) : item.type;
    if (!wantDom || !wantCod) return { valid: false, error: "먼저 양끝 대상(entity)을 매핑하세요." };
    const ep = pathEndpoints(tgtSchema, expr);
    if (!ep.valid) return ep;
    if (ep.dom !== wantDom || ep.cod !== wantCod) {
      return { valid: false, error: `경로의 타입은 ${wantDom} → ${wantCod} 이어야 하지만 ${ep.dom} → ${ep.cod} 입니다.` };
    }
    if (kind === "attr" && !ep.endsWithAttr) {
      return { valid: false, error: "속성의 상은 대상 스키마의 속성으로 끝나는 경로여야 합니다." };
    }
    return { valid: true, path: ep.path };
  }

  function generalUsedNames(parsed) {
    const used = new Set(RESERVED);
    for (const fr of parsed.frames) {
      used.add(fr.name);
      for (const e of fr.entities) used.add(e);
      for (const f of fr.fks) used.add(f.name);
      for (const q of fr.equations) used.add(q.name);
    }
    for (const f of parsed.functors) used.add(f.name);
    return used;
  }

  /** Replace an identifier on the given (1-based) lines, or on every top-level line when none given. */
  function renameOnLines(lines, oldName, newName, lineNos = null) {
    const top = lineNos ? new Set(lineNos) : new Set(topLevelLines(lines).map((x) => x.line));
    return lines.map((ln, i) => (top.has(i + 1) ? replaceIdentInExpr(ln, oldName, newName) : ln));
  }

  /** Remove one name from a `kw a, b, c : …` declaration line; returns null when the line would be empty. */
  function dropNameFromDecl(line, name) {
    const m = line.match(/^(\s*(?:objects?|morphism|hom|category)\s+)([^:]+?)(\s*:.*)?$/);
    if (!m) return line;
    const names = splitNames(m[2]).filter((n) => n !== name);
    if (!names.length) return null;
    return `${m[1]}${names.join(", ")}${m[3] || ""}`;
  }

  function deleteLines(lines, lineNos) {
    const drop = new Set(lineNos);
    return lines.filter((_, i) => !drop.has(i + 1));
  }

  function mutateCategory(parsed, fr, action) {
    let lines = parsed.lines.slice();
    const used = generalUsedNames(parsed);
    const insertAt = (newLines) => {
      const after = fr.lastLine || fr.line;
      const copy = lines.slice();
      copy.splice(after, 0, ...newLines);
      return copy.join("\n");
    };
    const declLines = () => {
      const out = [];
      for (const item of topLevelLines(lines)) {
        if (/^(category|objects?|morphism|hom|functor|nat|adjunction)\s/.test(item.text)) out.push(item.line);
      }
      return out;
    };
    const axiomsUsing = (names) => fr.equations.filter((q) => [...q.lhs, ...q.rhs, ...parsePathTokens(q.lhsText), ...parsePathTokens(q.rhsText)].some((t) => names.has(t))).map((q) => q.line);
    switch (action.type) {
      case "renameSchema": {
        const nn = (action.newName || "").trim();
        if (nn === fr.name) return { text: lines.join("\n") };
        const err = checkIdent(nn, "범주", used);
        if (err) return { error: err };
        return { text: renameOnLines(lines, fr.name, nn, declLines()).join("\n"), select: { kind: "schema", schema: nn } };
      }
      case "deleteSchema": {
        const morphs = new Set(fr.fks.map((f) => f.name));
        const drop = new Set([...axiomsUsing(morphs), ...fr.fks.map((f) => f.line)]);
        for (const fn of parsed.functors) if (fn.source === fr.name || fn.target === fr.name) drop.add(fn.line);
        for (const n of fr.entities) if (fr.entityLines[n]) drop.add(fr.entityLines[n]);
        lines = lines.map((ln, i) => {
          if (!fr.declLines.includes(i + 1)) return ln;
          const left = dropNameFromDecl(ln, fr.name);
          if (left === null) { drop.add(i + 1); return ln; }
          return left;
        });
        return { text: deleteLines(lines, [...drop]).join("\n").replace(/\n{3,}/g, "\n\n"), select: null };
      }
      case "addEntity": {
        const name = (action.name || "").trim() || freshName("X", used);
        const err = checkIdent(name, "대상", used);
        if (err) return { error: err };
        return { text: insertAt([`object ${name} : ${fr.name}`]), select: { kind: "entity", schema: fr.name, entity: name }, newEntity: name };
      }
      case "renameEntity": {
        if (fr.derived.has(action.entity)) return { error: "F(A)나 A × B 같은 합성 대상은 직접 이름을 바꿀 수 없습니다." };
        const nn = (action.newName || "").trim();
        if (nn === action.entity) return { text: lines.join("\n") };
        used.delete(action.entity);
        const err = checkIdent(nn, "대상", used);
        if (err) return { error: err };
        return { text: renameOnLines(lines, action.entity, nn).join("\n"), select: { kind: "entity", schema: fr.name, entity: nn } };
      }
      case "deleteEntity": {
        const ent = action.entity;
        if (fr.derived.has(ent)) return { error: "합성 대상은 그것을 쓰는 사상을 지우면 사라집니다." };
        const gone = fr.fks.filter((f) => parsePathTokens(f.src).includes(ent) || parsePathTokens(f.dst).includes(ent));
        const drop = new Set([...gone.map((f) => f.line), ...axiomsUsing(new Set(gone.map((f) => f.name)))]);
        const at = fr.entityLines[ent];
        if (at) {
          const left = dropNameFromDecl(lines[at - 1], ent);
          if (left === null) drop.add(at); else lines[at - 1] = left;
        }
        return { text: deleteLines(lines, [...drop]).join("\n"), select: { kind: "schema", schema: fr.name } };
      }
      case "addFk": {
        const name = (action.name || "").trim() || freshName("f", used);
        const err = checkIdent(name, "사상", used);
        if (err) return { error: err };
        return { text: insertAt([`morphism ${name} : ${action.src} -> ${action.dst}`]), select: { kind: "fk", schema: fr.name, name }, newFk: name };
      }
      case "updateFk": {
        const f = fr.fks.find((x) => x.name === action.name);
        if (!f) return { error: `사상 \`${action.name}\`을(를) 찾을 수 없습니다.` };
        const nn = (action.newName || f.name).trim();
        if (nn !== f.name) {
          used.delete(f.name);
          const err = checkIdent(nn, "사상", used);
          if (err) return { error: err };
          lines = renameOnLines(lines, f.name, nn);
        }
        const src = (action.src || f.src).trim();
        const dst = (action.dst || f.dst).trim();
        if (src !== f.src || dst !== f.dst) {
          const left = dropNameFromDecl(lines[f.line - 1], nn);
          const decl = `morphism ${nn} : ${src} -> ${dst}`;
          if (left === null) lines[f.line - 1] = decl;
          else lines.splice(f.line, 0, decl), (lines[f.line - 1] = left);
        }
        return { text: lines.join("\n"), select: { kind: "fk", schema: fr.name, name: nn } };
      }
      case "deleteFk": {
        const f = fr.fks.find((x) => x.name === action.name);
        if (!f) return { error: `사상 \`${action.name}\`을(를) 찾을 수 없습니다.` };
        const drop = new Set(axiomsUsing(new Set([f.name])));
        const left = dropNameFromDecl(lines[f.line - 1], f.name);
        if (left === null) drop.add(f.line); else lines[f.line - 1] = left;
        return { text: deleteLines(lines, [...drop]).join("\n"), select: { kind: "schema", schema: fr.name } };
      }
      case "addEquation": {
        const name = (action.name || "").trim() || freshName("ax", used);
        const err = checkIdent(name, "공리", used);
        if (err) return { error: err };
        const l = (action.lhsText || "").trim();
        const r = (action.rhsText || "").trim();
        if (!l || !r) return { error: "공리의 양변이 필요합니다." };
        return { text: insertAt([`axiom ${name} : ${l} = ${r}`]), select: { kind: "equation", schema: fr.name, name } };
      }
      case "updateEquation": {
        const q = fr.equations.find((x) => x.name === action.name);
        if (!q) return { error: `공리 \`${action.name}\`을(를) 찾을 수 없습니다.` };
        const nn = (action.newName || q.name).trim();
        if (nn !== q.name) {
          used.delete(q.name);
          const err = checkIdent(nn, "공리", used);
          if (err) return { error: err };
        }
        lines[q.line - 1] = `axiom ${nn} : ${(action.lhsText ?? q.lhsText).trim()} = ${(action.rhsText ?? q.rhsText).trim()}`;
        return { text: lines.join("\n"), select: { kind: "equation", schema: fr.name, name: nn } };
      }
      case "deleteEquation": {
        const q = fr.equations.find((x) => x.name === action.name);
        if (!q) return { error: `공리 \`${action.name}\`을(를) 찾을 수 없습니다.` };
        return { text: deleteLines(lines, [q.line]).join("\n"), select: { kind: "schema", schema: fr.name } };
      }
      default:
        return { error: "범주에서는 할 수 없는 편집입니다." };
    }
  }

  /** General-category edits, or null when the action is a database-schema edit. */
  function mutateGeneral(parsed, action) {
    const lines = parsed.lines;
    if (action.type === "addSchema" && action.kind === "category") {
      const used = generalUsedNames(parsed);
      const name = (action.name || "").trim() || freshName("C", used);
      const err = checkIdent(name, "범주", used);
      if (err) return { error: err };
      used.add(name);
      const a = freshName("A", used); used.add(a);
      const b = freshName("B", used); used.add(b);
      const f = freshName("f", used);
      const body = [`category ${name}`, `object ${a}, ${b} : ${name}`, `morphism ${f} : ${a} -> ${b}`];
      return { text: appendLines(lines, body), select: { kind: "schema", schema: name }, newSchema: name };
    }
    if (action.type === "addMapping") {
      const s = parsed.frames.find((x) => x.name === action.source);
      const t = parsed.frames.find((x) => x.name === action.target);
      if (s?.kind === "category" && t?.kind === "category") {
        const used = generalUsedNames(parsed);
        const name = (action.name || "").trim() || freshName("F", used);
        const err = checkIdent(name, "함자", used);
        if (err) return { error: err };
        const copy = lines.slice();
        copy.splice(Math.max(s.lastLine || s.line, t.lastLine || t.line), 0, `functor ${name} : ${s.name} -> ${t.name}`);
        return { text: copy.join("\n"), select: { kind: "mapping", mapping: name }, newMapping: name };
      }
      if ((s && s.kind !== "schema") || (t && t.kind !== "schema")) return { error: "함자는 두 범주 사이에, 매핑은 두 스키마 사이에만 만들 수 있습니다." };
      return null;
    }
    if (action.type === "deleteMapping") {
      const fn = parsed.functors.find((x) => x.name === action.name);
      if (!fn) return null;
      const drop = [fn.line];
      for (const item of topLevelLines(lines)) {
        const m = item.text.match(/^nat\s+\S+\s*:\s*(\S+)\s*(?:=>|⇒)\s*(\S+)$/);
        if (m && (m[1] === fn.name || m[2] === fn.name)) drop.push(item.line);
      }
      return { text: deleteLines(lines, drop).join("\n"), select: null };
    }
    const fr = action.schema ? parsed.frames.find((x) => x.name === action.schema) : null;
    if (!fr || fr.kind === "schema") return null;
    return mutateCategory(parsed, fr, action);
  }

  function mutate(text, action) {
    const parsed = parseSource(text);
    const lines = parsed.lines;
    const general = mutateGeneral(parsed, action);
    if (general) return general;
    const findSchema = (name) => parsed.schemas.find((s) => s.name === name);
    const findMapping = (name) => parsed.mappings.find((m) => m.name === name);

    switch (action.type) {
      case "addSchema": {
        const used = new Set(parsed.schemas.map((s) => s.name));
        const name = (action.name || "").trim() || freshName("S", used);
        const err = checkIdent(name, "스키마", used);
        if (err) return { error: err };
        const entName = (action.entity || "").trim() || "Entity1";
        const newSchema = { name, entities: [entName], fks: [], attrs: [], equations: [] };
        const nextText = appendLines(lines, schemaToLines(newSchema));
        return { text: nextText, select: { kind: "schema", schema: name }, newSchema: name };
      }

      case "renameSchema": {
        const sc = findSchema(action.schema);
        if (!sc) return { error: `스키마 \`${action.schema}\`을(를) 찾을 수 없습니다.` };
        const newName = (action.newName || "").trim();
        if (newName === sc.name) return { text };
        const used = new Set(parsed.schemas.map((s) => s.name));
        const err = checkIdent(newName, "스키마", used);
        if (err) return { error: err };
        const out = lines.map((ln, idx) => {
          const lineNo = idx + 1;
          if (lineNo === sc.line) return ln.replace(new RegExp(`^(\\s*schema\\s+)${sc.name}\\b`), `$1${newName}`);
          let updated = ln;
          if (parsed.mappings.some((m) => lineNo === m.line)) {
            updated = updated.replace(new RegExp(`\\b${sc.name}\\b`, "g"), newName);
          }
          if (parsed.instances.some((inst) => lineNo === inst.line)) {
            updated = updated.replace(new RegExp(`(:\\s*)${sc.name}\\b`), `$1${newName}`);
          }
          updated = updated.replace(new RegExp(`\\b${sc.name}\\.`, "g"), `${newName}.`);
          return updated;
        });
        return { text: out.join("\n"), select: { kind: "schema", schema: newName } };
      }

      case "deleteSchema": {
        const sc = findSchema(action.schema);
        if (!sc) return { error: `스키마 \`${action.schema}\`을(를) 찾을 수 없습니다.` };
        // Remove mappings referencing this schema and the schema block itself from bottom to top.
        const toDrop = [sc, ...parsed.mappings.filter((m) => m.source === sc.name || m.target === sc.name)]
          .sort((a, b) => b.line - a.line);
        let cur = lines.slice();
        for (const blk of toDrop) {
          cur.splice(blk.line - 1, blk.endLine - blk.line + 1);
        }
        return { text: cur.join("\n").replace(/\n{3,}/g, "\n\n"), select: null };
      }

      case "cloneSchemaForEvolution": {
        const sc = findSchema(action.schema);
        if (!sc) return { error: `스키마 \`${action.schema}\`을(를) 찾을 수 없습니다.` };
        const usedS = new Set(parsed.schemas.map((s) => s.name));
        const newName = (action.newName || "").trim() || freshName(`${sc.name}_v2`, usedS);
        const errS = checkIdent(newName, "스키마", usedS);
        if (errS) return { error: errS };
        const usedM = new Set(parsed.mappings.map((m) => m.name));
        const mapName = (action.mappingName || "").trim() || freshName(`Evolve_${sc.name}`, usedM);
        const errM = checkIdent(mapName, "매핑", usedM);
        if (errM) return { error: errM };
        const cloned = {
          name: newName,
          entities: [...sc.entities],
          fks: sc.fks.map((f) => ({ ...f })),
          attrs: sc.attrs.map((a) => ({ ...a })),
          equations: sc.equations.map((e) => ({ ...e })),
        };
        const mp = {
          name: mapName,
          source: sc.name,
          target: newName,
          entities: sc.entities.map((e) => ({ src: e, dst: e })),
          fks: sc.fks.map((f) => ({ name: f.name, expr: f.name })),
          attrs: sc.attrs.map((a) => ({ name: a.name, expr: a.name })),
        };
        const nextText = insertLinesAfter(lines, sc.endLine, [...schemaToLines(cloned), "", ...mappingToLines(mp)]);
        return {
          text: nextText,
          select: { kind: "schema", schema: newName },
          newSchema: newName,
          newMapping: mapName,
        };
      }

      case "importSchemaJson": {
        const defn = action.definition;
        if (!defn || !defn.name) return { error: "가져올 스키마 정의가 없습니다." };
        const scObj = schemaFromJson(defn);
        const existing = findSchema(scObj.name);
        if (existing) {
          return { text: replaceLines(lines, existing.line, existing.endLine, schemaToLines(scObj)), select: { kind: "schema", schema: scObj.name } };
        }
        return { text: appendLines(lines, schemaToLines(scObj)), select: { kind: "schema", schema: scObj.name } };
      }

      case "addEntity": {
        const sc = findSchema(action.schema);
        if (!sc) return { error: `스키마 \`${action.schema}\`을(를) 찾을 수 없습니다.` };
        const used = schemaUsedNames(sc);
        const name = (action.name || "").trim() || freshName("Entity", used);
        const err = checkIdent(name, "대상", used);
        if (err) return { error: err };
        sc.entities.push(name);
        return {
          text: replaceLines(lines, sc.line, sc.endLine, schemaToLines(sc)),
          select: { kind: "entity", schema: sc.name, entity: name },
          newEntity: name,
        };
      }

      case "renameEntity": {
        const sc = findSchema(action.schema);
        if (!sc) return { error: `스키마 \`${action.schema}\`을(를) 찾을 수 없습니다.` };
        const oldName = action.entity;
        const newName = (action.newName || "").trim();
        if (oldName === newName) return { text };
        const used = schemaUsedNames(sc);
        used.delete(oldName);
        const err = checkIdent(newName, "대상", used);
        if (err) return { error: err };
        sc.entities = sc.entities.map((e) => (e === oldName ? newName : e));
        sc.fks.forEach((f) => {
          if (f.src === oldName) f.src = newName;
          if (f.dst === oldName) f.dst = newName;
        });
        sc.attrs.forEach((a) => {
          if (a.src === oldName) a.src = newName;
        });
        sc.equations.forEach((e) => {
          e.lhsText = replaceIdentInExpr(e.lhsText, oldName, newName);
          e.rhsText = replaceIdentInExpr(e.rhsText, oldName, newName);
          if (e.entity === oldName) e.entity = newName;
        });
        let curLines = replaceLines(lines, sc.line, sc.endLine, schemaToLines(sc)).split("\n");
        const reparsed = parseSource(curLines.join("\n"));
        for (let i = reparsed.mappings.length - 1; i >= 0; i--) {
          const mp = reparsed.mappings[i];
          let touched = false;
          if (mp.source === sc.name) {
            mp.entities.forEach((e) => { if (e.src === oldName) { e.src = newName; touched = true; } });
          }
          if (mp.target === sc.name) {
            mp.entities.forEach((e) => { if (e.dst === oldName) { e.dst = newName; touched = true; } });
          }
          if (touched) curLines = replaceLines(curLines, mp.line, mp.endLine, mappingToLines(mp)).split("\n");
        }
        // Update literal instance row declarations of this schema.
        const rep2 = parseSource(curLines.join("\n"));
        for (const inst of rep2.instances) {
          if (inst.schema !== sc.name || !inst.isLiteral) continue;
          for (const row of inst.rows) {
            if (row.entity === oldName) {
              curLines[row.line - 1] = curLines[row.line - 1].replace(
                new RegExp(`^(\\s*)${oldName}(\\s+)`),
                `$1${newName}$2`,
              );
            }
          }
        }
        return { text: curLines.join("\n"), select: { kind: "entity", schema: sc.name, entity: newName } };
      }

      case "deleteEntity": {
        const sc = findSchema(action.schema);
        if (!sc) return { error: `스키마 \`${action.schema}\`을(를) 찾을 수 없습니다.` };
        if (sc.entities.length <= 1) {
          return { error: "스키마에는 최소 1개의 대상(entity)이 필요합니다. 스키마를 지우려면 스키마 헤더를 선택해 삭제하세요." };
        }
        const ent = action.entity;
        const removedArrows = new Set([
          ...sc.fks.filter((f) => f.src === ent || f.dst === ent).map((f) => f.name),
          ...sc.attrs.filter((a) => a.src === ent).map((a) => a.name),
        ]);
        sc.entities = sc.entities.filter((e) => e !== ent);
        sc.fks = sc.fks.filter((f) => f.src !== ent && f.dst !== ent);
        sc.attrs = sc.attrs.filter((a) => a.src !== ent);
        sc.equations = sc.equations.filter((eq) => {
          if (eq.entity === ent) return false;
          const refs = [...eq.lhs, ...eq.rhs];
          if (refs.some((r) => removedArrows.has(r))) return false;
          if (parseIdEntity(eq.lhsText) === ent || parseIdEntity(eq.rhsText) === ent) return false;
          return true;
        });
        let curLines = replaceLines(lines, sc.line, sc.endLine, schemaToLines(sc)).split("\n");
        const rep = parseSource(curLines.join("\n"));
        for (let i = rep.mappings.length - 1; i >= 0; i--) {
          const mp = rep.mappings[i];
          let touched = false;
          if (mp.source === sc.name) {
            mp.entities = mp.entities.filter((e) => { if (e.src === ent) { touched = true; return false; } return true; });
            mp.fks = mp.fks.filter((f) => { if (removedArrows.has(f.name)) { touched = true; return false; } return true; });
            mp.attrs = mp.attrs.filter((a) => { if (removedArrows.has(a.name)) { touched = true; return false; } return true; });
          }
          if (mp.target === sc.name) {
            mp.entities = mp.entities.filter((e) => { if (e.dst === ent) { touched = true; return false; } return true; });
            mp.fks = mp.fks.filter((f) => {
              const tokens = parsePathTokens(f.expr);
              if (tokens.some((t) => removedArrows.has(t)) || parseIdEntity(f.expr) === ent) { touched = true; return false; }
              return true;
            });
            mp.attrs = mp.attrs.filter((a) => {
              const tokens = parsePathTokens(a.expr);
              if (tokens.some((t) => removedArrows.has(t))) { touched = true; return false; }
              return true;
            });
          }
          if (touched) curLines = replaceLines(curLines, mp.line, mp.endLine, mappingToLines(mp)).split("\n");
        }
        return { text: curLines.join("\n"), select: { kind: "schema", schema: sc.name } };
      }

      case "addFk": {
        const sc = findSchema(action.schema);
        if (!sc) return { error: `스키마 \`${action.schema}\`을(를) 찾을 수 없습니다.` };
        if (!sc.entities.includes(action.src) || !sc.entities.includes(action.dst)) {
          return { error: "외래 키의 출발과 도착은 같은 스키마의 대상이어야 합니다." };
        }
        const used = schemaUsedNames(sc);
        const name = (action.name || "").trim() || freshName("fk", used);
        const err = checkIdent(name, "외래 키", used);
        if (err) return { error: err };
        sc.fks.push({ name, src: action.src, dst: action.dst });
        return {
          text: replaceLines(lines, sc.line, sc.endLine, schemaToLines(sc)),
          select: { kind: "fk", schema: sc.name, name },
          newFk: name,
        };
      }

      case "updateFk": {
        const sc = findSchema(action.schema);
        if (!sc) return { error: `스키마 \`${action.schema}\`을(를) 찾을 수 없습니다.` };
        const fk = sc.fks.find((f) => f.name === action.name);
        if (!fk) return { error: `외래 키 \`${action.name}\`을(를) 찾을 수 없습니다.` };
        const newName = (action.newName || fk.name).trim();
        const used = schemaUsedNames(sc);
        used.delete(fk.name);
        if (newName !== fk.name) {
          const err = checkIdent(newName, "외래 키", used);
          if (err) return { error: err };
          sc.equations.forEach((eq) => {
            eq.lhsText = replaceIdentInExpr(eq.lhsText, fk.name, newName);
            eq.rhsText = replaceIdentInExpr(eq.rhsText, fk.name, newName);
          });
        }
        const oldName = fk.name;
        fk.name = newName;
        if (action.src && sc.entities.includes(action.src)) fk.src = action.src;
        if (action.dst && sc.entities.includes(action.dst)) fk.dst = action.dst;
        let curLines = replaceLines(lines, sc.line, sc.endLine, schemaToLines(sc)).split("\n");
        if (newName !== oldName) {
          const rep = parseSource(curLines.join("\n"));
          for (let i = rep.mappings.length - 1; i >= 0; i--) {
            const mp = rep.mappings[i];
            let touched = false;
            if (mp.source === sc.name) {
              mp.fks.forEach((f) => { if (f.name === oldName) { f.name = newName; touched = true; } });
            }
            if (mp.target === sc.name) {
              mp.fks.forEach((f) => { f.expr = replaceIdentInExpr(f.expr, oldName, newName); touched = true; });
              mp.attrs.forEach((a) => { a.expr = replaceIdentInExpr(a.expr, oldName, newName); touched = true; });
            }
            if (touched) curLines = replaceLines(curLines, mp.line, mp.endLine, mappingToLines(mp)).split("\n");
          }
        }
        return { text: curLines.join("\n"), select: { kind: "fk", schema: sc.name, name: newName } };
      }

      case "deleteFk": {
        const sc = findSchema(action.schema);
        if (!sc) return { error: `스키마 \`${action.schema}\`을(를) 찾을 수 없습니다.` };
        sc.fks = sc.fks.filter((f) => f.name !== action.name);
        sc.equations = sc.equations.filter((eq) => ![...eq.lhs, ...eq.rhs].includes(action.name));
        let curLines = replaceLines(lines, sc.line, sc.endLine, schemaToLines(sc)).split("\n");
        const rep = parseSource(curLines.join("\n"));
        for (let i = rep.mappings.length - 1; i >= 0; i--) {
          const mp = rep.mappings[i];
          let touched = false;
          if (mp.source === sc.name) {
            mp.fks = mp.fks.filter((f) => { if (f.name === action.name) { touched = true; return false; } return true; });
          }
          if (mp.target === sc.name) {
            mp.fks = mp.fks.filter((f) => { if (parsePathTokens(f.expr).includes(action.name)) { touched = true; return false; } return true; });
            mp.attrs = mp.attrs.filter((a) => { if (parsePathTokens(a.expr).includes(action.name)) { touched = true; return false; } return true; });
          }
          if (touched) curLines = replaceLines(curLines, mp.line, mp.endLine, mappingToLines(mp)).split("\n");
        }
        return { text: curLines.join("\n"), select: { kind: "schema", schema: sc.name } };
      }

      case "addAttr": {
        const sc = findSchema(action.schema);
        if (!sc) return { error: `스키마 \`${action.schema}\`을(를) 찾을 수 없습니다.` };
        if (!sc.entities.includes(action.entity)) return { error: "속성을 추가할 대상이 없습니다." };
        const ty = TYPES.includes(action.attrType) ? action.attrType : "String";
        const used = schemaUsedNames(sc);
        const name = (action.name || "").trim() || freshName("attr", used);
        const err = checkIdent(name, "속성", used);
        if (err) return { error: err };
        sc.attrs.push({ name, src: action.entity, type: ty });
        return {
          text: replaceLines(lines, sc.line, sc.endLine, schemaToLines(sc)),
          select: { kind: "attr", schema: sc.name, entity: action.entity, name },
          newAttr: name,
        };
      }

      case "updateAttr": {
        const sc = findSchema(action.schema);
        if (!sc) return { error: `스키마 \`${action.schema}\`을(를) 찾을 수 없습니다.` };
        const attr = sc.attrs.find((a) => a.name === action.name);
        if (!attr) return { error: `속성 \`${action.name}\`을(를) 찾을 수 없습니다.` };
        const newName = (action.newName || attr.name).trim();
        const used = schemaUsedNames(sc);
        used.delete(attr.name);
        if (newName !== attr.name) {
          const err = checkIdent(newName, "속성", used);
          if (err) return { error: err };
          sc.equations.forEach((eq) => {
            eq.lhsText = replaceIdentInExpr(eq.lhsText, attr.name, newName);
            eq.rhsText = replaceIdentInExpr(eq.rhsText, attr.name, newName);
          });
        }
        const oldName = attr.name;
        attr.name = newName;
        if (action.attrType && TYPES.includes(action.attrType)) attr.type = action.attrType;
        if (action.entity && sc.entities.includes(action.entity)) attr.src = action.entity;
        let curLines = replaceLines(lines, sc.line, sc.endLine, schemaToLines(sc)).split("\n");
        if (newName !== oldName) {
          const rep = parseSource(curLines.join("\n"));
          for (let i = rep.mappings.length - 1; i >= 0; i--) {
            const mp = rep.mappings[i];
            let touched = false;
            if (mp.source === sc.name) {
              mp.attrs.forEach((a) => { if (a.name === oldName) { a.name = newName; touched = true; } });
            }
            if (mp.target === sc.name) {
              mp.attrs.forEach((a) => { a.expr = replaceIdentInExpr(a.expr, oldName, newName); touched = true; });
            }
            if (touched) curLines = replaceLines(curLines, mp.line, mp.endLine, mappingToLines(mp)).split("\n");
          }
        }
        return { text: curLines.join("\n"), select: { kind: "attr", schema: sc.name, entity: attr.src, name: newName } };
      }

      case "deleteAttr": {
        const sc = findSchema(action.schema);
        if (!sc) return { error: `스키마 \`${action.schema}\`을(를) 찾을 수 없습니다.` };
        sc.attrs = sc.attrs.filter((a) => a.name !== action.name);
        sc.equations = sc.equations.filter((eq) => ![...eq.lhs, ...eq.rhs].includes(action.name));
        let curLines = replaceLines(lines, sc.line, sc.endLine, schemaToLines(sc)).split("\n");
        const rep = parseSource(curLines.join("\n"));
        for (let i = rep.mappings.length - 1; i >= 0; i--) {
          const mp = rep.mappings[i];
          let touched = false;
          if (mp.source === sc.name) {
            mp.attrs = mp.attrs.filter((a) => { if (a.name === action.name) { touched = true; return false; } return true; });
          }
          if (mp.target === sc.name) {
            mp.attrs = mp.attrs.filter((a) => { if (parsePathTokens(a.expr).includes(action.name)) { touched = true; return false; } return true; });
          }
          if (touched) curLines = replaceLines(curLines, mp.line, mp.endLine, mappingToLines(mp)).split("\n");
        }
        return { text: curLines.join("\n"), select: { kind: "schema", schema: sc.name } };
      }

      case "addEquation": {
        const sc = findSchema(action.schema);
        if (!sc) return { error: `스키마 \`${action.schema}\`을(를) 찾을 수 없습니다.` };
        const check = validateEquation(sc, action.lhsText, action.rhsText);
        if (!check.valid) return { error: check.error };
        const used = schemaUsedNames(sc);
        const name = (action.name || "").trim() || freshName("eq", used);
        const err = checkIdent(name, "경로 등식", used);
        if (err) return { error: err };
        sc.equations.push({
          name, entity: check.entity, lhs: check.lhs, rhs: check.rhs,
          lhsText: action.lhsText.trim(), rhsText: action.rhsText.trim(),
        });
        return {
          text: replaceLines(lines, sc.line, sc.endLine, schemaToLines(sc)),
          select: { kind: "equation", schema: sc.name, name },
        };
      }

      case "updateEquation": {
        const sc = findSchema(action.schema);
        if (!sc) return { error: `스키마 \`${action.schema}\`을(를) 찾을 수 없습니다.` };
        const eq = sc.equations.find((e) => e.name === action.name);
        if (!eq) return { error: `등식 \`${action.name}\`을(를) 찾을 수 없습니다.` };
        const lhsText = (action.lhsText ?? eq.lhsText).trim();
        const rhsText = (action.rhsText ?? eq.rhsText).trim();
        const check = validateEquation(sc, lhsText, rhsText);
        if (!check.valid) return { error: check.error };
        const newName = (action.newName || eq.name).trim();
        const used = schemaUsedNames(sc);
        used.delete(eq.name);
        if (newName !== eq.name) {
          const err = checkIdent(newName, "경로 등식", used);
          if (err) return { error: err };
        }
        eq.name = newName;
        eq.entity = check.entity;
        eq.lhs = check.lhs;
        eq.rhs = check.rhs;
        eq.lhsText = lhsText;
        eq.rhsText = rhsText;
        return {
          text: replaceLines(lines, sc.line, sc.endLine, schemaToLines(sc)),
          select: { kind: "equation", schema: sc.name, name: newName },
        };
      }

      case "deleteEquation": {
        const sc = findSchema(action.schema);
        if (!sc) return { error: `스키마 \`${action.schema}\`을(를) 찾을 수 없습니다.` };
        sc.equations = sc.equations.filter((e) => e.name !== action.name);
        return {
          text: replaceLines(lines, sc.line, sc.endLine, schemaToLines(sc)),
          select: { kind: "schema", schema: sc.name },
        };
      }

      case "addMapping": {
        const src = findSchema(action.source);
        const tgt = findSchema(action.target);
        if (!src || !tgt) return { error: "원본 스키마와 대상 스키마를 모두 선택하세요." };
        const used = new Set(parsed.mappings.map((m) => m.name));
        const name = (action.name || "").trim() || freshName("F", used);
        const err = checkIdent(name, "매핑", used);
        if (err) return { error: err };
        const entMap = new Map();
        const entities = src.entities.map((e) => {
          const dst = tgt.entities.includes(e) ? e : tgt.entities[0];
          entMap.set(e, dst);
          return { src: e, dst };
        });
        const fks = [];
        for (const f of src.fks) {
          const tf = tgt.fks.find((x) => x.name === f.name && x.src === entMap.get(f.src) && x.dst === entMap.get(f.dst));
          if (tf) fks.push({ name: f.name, expr: tf.name });
          else if (entMap.get(f.src) === entMap.get(f.dst)) fks.push({ name: f.name, expr: `id(${entMap.get(f.src)})` });
        }
        const attrs = [];
        for (const a of src.attrs) {
          const ta = tgt.attrs.find((x) => x.name === a.name && x.src === entMap.get(a.src) && x.type === a.type);
          if (ta) attrs.push({ name: a.name, expr: ta.name });
        }
        const mp = { name, source: src.name, target: tgt.name, entities, fks, attrs };
        return {
          text: insertLinesAfter(lines, Math.max(src.endLine, tgt.endLine), mappingToLines(mp)),
          select: { kind: "mapping", mapping: name },
          newMapping: name,
        };
      }

      case "deleteMapping": {
        const mp = findMapping(action.name);
        if (!mp) return { error: `매핑 \`${action.name}\`을(를) 찾을 수 없습니다.` };
        return { text: replaceLines(lines, mp.line, mp.endLine, []), select: null };
      }

      case "setMappingEntity": {
        const src = findSchema(action.source);
        const tgt = findSchema(action.target);
        if (!src || !tgt) return { error: "스키마를 찾을 수 없습니다." };
        let mp = action.mapping ? findMapping(action.mapping) : parsed.mappings.find((m) => m.source === src.name && m.target === tgt.name);
        if (!mp) {
          const created = mutate(text, { type: "addMapping", source: src.name, target: tgt.name, name: action.mapping });
          if (created.error) return created;
          const rep = parseSource(created.text);
          mp = rep.mappings.find((m) => m.name === created.newMapping);
          const idx = mp.entities.findIndex((e) => e.src === action.srcEntity);
          if (idx >= 0) mp.entities[idx].dst = action.dstEntity;
          else mp.entities.push({ src: action.srcEntity, dst: action.dstEntity });
          return {
            text: replaceLines(rep.lines, mp.line, mp.endLine, mappingToLines(mp)),
            select: { kind: "mapping", mapping: mp.name, srcEntity: action.srcEntity },
          };
        }
        const idx = mp.entities.findIndex((e) => e.src === action.srcEntity);
        if (idx >= 0) mp.entities[idx].dst = action.dstEntity;
        else mp.entities.push({ src: action.srcEntity, dst: action.dstEntity });
        // Drop arrow mappings whose type no longer matches the updated entity image.
        mp.fks = mp.fks.filter((f) => validateMappingPath(mp, src, tgt, "fk", f.name, f.expr).valid);
        mp.attrs = mp.attrs.filter((a) => validateMappingPath(mp, src, tgt, "attr", a.name, a.expr).valid);
        return {
          text: replaceLines(lines, mp.line, mp.endLine, mappingToLines(mp)),
          select: { kind: "mapping", mapping: mp.name, srcEntity: action.srcEntity },
        };
      }

      case "setMappingArrow": {
        const mp = findMapping(action.mapping);
        if (!mp) return { error: `매핑 \`${action.mapping}\`을(를) 찾을 수 없습니다.` };
        const src = findSchema(mp.source);
        const tgt = findSchema(mp.target);
        const check = validateMappingPath(mp, src, tgt, action.kind, action.key, action.pathText);
        if (!check.valid) return { error: check.error };
        const list = action.kind === "fk" ? mp.fks : mp.attrs;
        const found = list.find((x) => x.name === action.key);
        if (found) found.expr = action.pathText.trim();
        else list.push({ name: action.key, expr: action.pathText.trim() });
        return {
          text: replaceLines(lines, mp.line, mp.endLine, mappingToLines(mp)),
          select: { kind: "mapping", mapping: mp.name },
        };
      }

      case "addMigrationStatement": {
        let next = text;
        if (action.database && DB_NAME_RE.test(action.database)) {
          if (!parsed.databases.some((d) => d.name === action.database)) {
            next = `database ${action.database}\n\n${next.trimStart()}`;
          }
        }
        const curLines = next.replace(/\r\n/g, "\n").split("\n");
        return { text: appendLines(curLines, [action.statement]), select: null };
      }

      default:
        return { error: `알 수 없는 편집 동작: ${action.type}` };
    }
  }

  // --------------------------------------------------------------------------- 2D Geometry & Hit-testing

  function defaultSchemaLayout(schema, frame, prevPositions = {}) {
    const ents = schema.entities;
    const n = ents.length;
    const cx = frame.x + frame.w / 2;
    const cy = frame.y + frame.h / 2 + 12;
    const rx = Math.max(70, frame.w * 0.31);
    const ry = Math.max(55, frame.h * 0.27);
    const placed = new Map();
    ents.forEach((ent, i) => {
      const saved = prevPositions[`${schema.name}.${ent}`];
      if (saved && Number.isFinite(saved.x) && Number.isFinite(saved.y)) {
        placed.set(ent, { x: saved.x, y: saved.y });
      } else if (n === 1) {
        placed.set(ent, { x: cx, y: cy });
      } else if (n === 2) {
        const off = Math.max(108, frame.w * 0.28);
        placed.set(ent, { x: cx + (i === 0 ? -off : off), y: cy });
      } else {
        const ang = -Math.PI / 2 + (2 * Math.PI * i) / n;
        placed.set(ent, { x: cx + Math.cos(ang) * rx, y: cy + Math.sin(ang) * ry });
      }
    });
    return placed;
  }

  const KIND_WORDS = {
    schema: { frame: "스키마", node: "대상(Entity)", arrow: "외래 키", eq: "경로 등식", addNode: "+ 대상", addEq: "= 등식", head: "schema" },
    category: { frame: "범주", node: "대상", arrow: "사상", eq: "공리", addNode: "+ 대상", addEq: "= 공리", head: "category" },
  };
  const kindWords = (fr) => KIND_WORDS[fr?.kind || "schema"] || KIND_WORDS.schema;

  function entityBoxSize(ent, schema) {
    if (schema.kind && schema.kind !== "schema") {
      return { w: Math.max(64, Math.min(220, ent.length * 8.5 + 28)), h: 32, attrs: [] };
    }
    const attrs = schema.attrs.filter((a) => a.src === ent);
    const titleW = Math.max(82, ent.length * 9 + 30);
    const attrW = attrs.reduce((m, a) => Math.max(m, (`${a.name} : ${a.type}`).length * 6.8 + 24), 0);
    const w = Math.max(106, Math.min(220, Math.max(titleW, attrW)));
    const h = 34 + attrs.length * 16 + 18; // header + attrs + "+속성" footer
    return { w, h, attrs };
  }

  function boxExitPoint(box, tx, ty, pad = 4) {
    const dx = tx - box.x;
    const dy = ty - box.y;
    if (!dx && !dy) return { x: box.x, y: box.y };
    const hw = box.w / 2 + pad;
    const hh = box.h / 2 + pad;
    const t = Math.min(dx ? hw / Math.abs(dx) : Infinity, dy ? hh / Math.abs(dy) : Infinity);
    return { x: box.x + dx * t, y: box.y + dy * t };
  }

  function distToSegment(px, py, ax, ay, bx, by) {
    const dx = bx - ax;
    const dy = by - ay;
    const lenSq = dx * dx + dy * dy;
    if (!lenSq) return Math.hypot(px - ax, py - ay);
    const t = Math.max(0, Math.min(1, ((px - ax) * dx + (py - ay) * dy) / lenSq));
    return Math.hypot(px - (ax + t * dx), py - (ay + t * dy));
  }

  function distToQuadBezier(px, py, p0, cp, p1) {
    let best = Infinity;
    let prev = p0;
    for (let i = 1; i <= 14; i++) {
      const t = i / 14;
      const mt = 1 - t;
      const x = mt * mt * p0.x + 2 * mt * t * cp.x + t * t * p1.x;
      const y = mt * mt * p0.y + 2 * mt * t * cp.y + t * t * p1.y;
      best = Math.min(best, distToSegment(px, py, prev.x, prev.y, x, y));
      prev = { x, y };
    }
    return best;
  }

  function buildScene(parsed, layoutState = {}) {
    const schemas = parsed.frames || parsed.schemas || [];
    const n = schemas.length;
    const gap = 85;
    const frameW = n <= 1 ? 760 : Math.max(415, Math.min(460, (920 - gap * (n - 1)) / Math.min(n, 2)));
    const frameH = 440;
    const savedFrames = layoutState.frames || {};
    const savedEnts = layoutState.entities || {};

    const sceneSchemas = [];
    const entityNodes = new Map(); // "S.E" -> node
    const fkArrows = [];
    const eqBadges = [];

    schemas.forEach((sc, idx) => {
      const col = n <= 2 ? idx : idx % 2;
      const row = n <= 2 ? 0 : Math.floor(idx / 2);
      const defX = n <= 1 ? 120 : 40 + col * (frameW + gap);
      const defY = 58 + row * (frameH + 64);
      const sf = savedFrames[sc.name];
      const frame = {
        schema: sc.name,
        x: sf && Number.isFinite(sf.x) ? sf.x : defX,
        y: sf && Number.isFinite(sf.y) ? sf.y : defY,
        w: sf && Number.isFinite(sf.w) ? sf.w : frameW,
        h: sf && Number.isFinite(sf.h) ? sf.h : frameH,
      };
      frame.addEntityBtn = { x: frame.x + frame.w - 134, y: frame.y + 7, w: 62, h: 20 };
      frame.addEqBtn = { x: frame.x + frame.w - 68, y: frame.y + 7, w: 60, h: 20 };
      sceneSchemas.push({ schema: sc, frame });

      const posMap = defaultSchemaLayout(sc, frame, savedEnts);
      for (const ent of sc.entities) {
        const p = posMap.get(ent);
        const sz = entityBoxSize(ent, sc);
        const x = Math.max(frame.x + sz.w / 2 + 16, Math.min(frame.x + frame.w - sz.w / 2 - 16, p.x));
        const y = Math.max(frame.y + sz.h / 2 + 40, Math.min(frame.y + frame.h - sz.h / 2 - 36, p.y));
        const attrs = sz.attrs.map((a, ai) => ({
          ...a,
          schema: sc.name,
          box: { x: x - sz.w / 2 + 6, y: y - sz.h / 2 + 30 + ai * 16, w: sz.w - 12, h: 15 },
        }));
        const addAttrBtn = sc.kind && sc.kind !== "schema" ? null : { x: x - sz.w / 2 + 8, y: y + sz.h / 2 - 18, w: sz.w - 16, h: 14 };
        const ports = [
          { side: "top", x, y: y - sz.h / 2 },
          { side: "right", x: x + sz.w / 2, y },
          { side: "bottom", x, y: y + sz.h / 2 },
          { side: "left", x: x - sz.w / 2, y },
        ];
        const node = {
          key: `${sc.name}.${ent}`, schema: sc.name, entity: ent, line: sc.entityLines[ent] || sc.line,
          x, y, w: sz.w, h: sz.h, attrs, addAttrBtn, ports, kind: sc.kind || "schema", derived: Boolean(sc.derived?.has(ent)),
        };
        entityNodes.set(node.key, node);
      }

      // Build FK curve geometry.
      const pairGroups = new Map();
      for (const fk of sc.fks) {
        if (fk.src === fk.dst) continue;
        const k = [fk.src, fk.dst].sort().join("\u0000");
        if (!pairGroups.has(k)) pairGroups.set(k, []);
        pairGroups.get(k).push(fk);
      }
      const loopCounts = new Map();
      for (const fk of sc.fks) {
        const a = entityNodes.get(`${sc.name}.${fk.src}`);
        const b = entityNodes.get(`${sc.name}.${fk.dst}`);
        if (!a || !b) continue;
        if (a === b) {
          const k = loopCounts.get(fk.src) || 0;
          loopCounts.set(fk.src, k + 1);
          const up = (a.y <= frame.y + frame.h / 2) !== (k % 2 === 1);
          const r = 20 + 8 * Math.floor(k / 2);
          const cy = a.y + (up ? -1 : 1) * (a.h / 2 + r);
          const lx = a.x;
          const ly = cy + (up ? -1 : 1) * (r + 12);
          fkArrows.push({
            schema: sc.name, fk, loop: true, a, b, up, r, cx: a.x, cy,
            labelBox: { x: lx - Math.max(24, fk.name.length * 4 + 8), y: ly - 9, w: Math.max(48, fk.name.length * 8 + 16), h: 18 },
          });
        } else {
          const group = pairGroups.get([fk.src, fk.dst].sort().join("\u0000"));
          const gi = group.indexOf(fk);
          let bend = (gi - (group.length - 1) / 2) * 44;
          if (fk.src > fk.dst) bend = -bend;
          const dx = b.x - a.x;
          const dy = b.y - a.y;
          const len = Math.hypot(dx, dy) || 1;
          const nx = -dy / len;
          const ny = dx / len;
          const cx = (a.x + b.x) / 2 + nx * bend;
          const cy = (a.y + b.y) / 2 + ny * bend;
          const s = boxExitPoint(a, cx, cy, 3);
          const e = boxExitPoint(b, cx, cy, 5);
          const cp = { x: 2 * cx - (s.x + e.x) / 2, y: 2 * cy - (s.y + e.y) / 2 };
          const lx = cx + nx * (bend >= 0 ? 12 : -12);
          const ly = cy + ny * (bend >= 0 ? 12 : -12);
          const lw = Math.max(40, fk.name.length * 7.5 + 14);
          fkArrows.push({
            schema: sc.name, fk, loop: false, a, b, bend, s, e, cp, cx, cy, nx, ny,
            labelBox: { x: lx - lw / 2, y: ly - 9, w: lw, h: 18 },
          });
        }
      }

      // Equation pills along the bottom of the frame.
      let ex = frame.x + 12;
      let ey = frame.y + frame.h - 26;
      for (const eq of sc.equations) {
        const text = `${eq.name}: ${eq.lhsText} = ${eq.rhsText}`;
        const pw = Math.min(frame.w - 24, Math.max(92, text.length * 6.5 + 18));
        if (ex + pw > frame.x + frame.w - 10) {
          ex = frame.x + 12;
          ey -= 22;
        }
        eqBadges.push({ schema: sc.name, eq, text, box: { x: ex, y: ey, w: pw, h: 19 } });
        ex += pw + 6;
      }
    });

    // Mapping functor arrows between schemas.
    const mappingArrows = [];
    const mappingBadges = [];
    for (const mp of parsed.mappings || []) {
      const sFrame = sceneSchemas.find((x) => x.schema.name === mp.source)?.frame;
      const tFrame = sceneSchemas.find((x) => x.schema.name === mp.target)?.frame;
      if (sFrame && tFrame) {
        const mx = (sFrame.x + sFrame.w / 2 + tFrame.x + tFrame.w / 2) / 2;
        const my = Math.min(sFrame.y, tFrame.y) + 18;
        const label = `${mp.name} : ${mp.source} → ${mp.target}`;
        const bw = Math.max(100, label.length * 7 + 18);
        mappingBadges.push({ mapping: mp, box: { x: mx - bw / 2, y: my - 11, w: bw, h: 22 } });
      }
      for (const em of mp.entities) {
        const a = entityNodes.get(`${mp.source}.${em.src}`);
        const b = entityNodes.get(`${mp.target}.${em.dst}`);
        if (a && b) {
          const s = boxExitPoint(a, b.x, b.y, 2);
          const e = boxExitPoint(b, a.x, a.y, 4);
          const cx = (s.x + e.x) / 2;
          const cy = (s.y + e.y) / 2 - 22;
          mappingArrows.push({ mapping: mp, srcEntity: em.src, dstEntity: em.dst, s, e, cp: { x: cx, y: cy } });
        }
      }
    }

    for (const fn of parsed.functors || []) {
      const sFrame = sceneSchemas.find((x) => x.schema.name === fn.source)?.frame;
      const tFrame = sceneSchemas.find((x) => x.schema.name === fn.target)?.frame;
      if (!sFrame || !tFrame) continue;
      const mx = (sFrame.x + sFrame.w / 2 + tFrame.x + tFrame.w / 2) / 2;
      const k = mappingBadges.filter((b) => b.mapping.functor).length;
      const my = Math.min(sFrame.y, tFrame.y) + 18 + 26 * k + (sFrame === tFrame ? sFrame.h - 60 : 0);
      const label = `${fn.name} : ${fn.source} → ${fn.target}`;
      const bw = Math.max(100, label.length * 7 + 18);
      mappingBadges.push({ mapping: fn, box: { x: mx - bw / 2, y: my - 11, w: bw, h: 22 } });
    }
    return { schemas: sceneSchemas, entityNodes, fkArrows, eqBadges, mappingArrows, mappingBadges };
  }

  function inBox(px, py, box, pad = 0) {
    return box && px >= box.x - pad && px <= box.x + box.w + pad && py >= box.y - pad && py <= box.y + box.h + pad;
  }

  function hitTestScene(scene, wx, wy) {
    // 1. Entity ports (highest priority when near border)
    for (const node of scene.entityNodes.values()) {
      for (const port of node.ports) {
        if (Math.hypot(wx - port.x, wy - port.y) <= 8) {
          return { kind: "port", schema: node.schema, entity: node.entity, node, port };
        }
      }
    }
    // 2. Schema frame header buttons
    for (const { schema, frame } of scene.schemas) {
      if (inBox(wx, wy, frame.addEntityBtn, 2)) return { kind: "btn-add-entity", schema: schema.name, frame };
      if (inBox(wx, wy, frame.addEqBtn, 2)) return { kind: "btn-add-eq", schema: schema.name, frame };
    }
    // 2.5 FK arrow label pills (drawn on top of arrows/edges so clicking a label hits the FK)
    for (const arr of scene.fkArrows) {
      if (inBox(wx, wy, arr.labelBox, 3)) return { kind: "fk", schema: arr.schema, name: arr.fk.name, fk: arr.fk, arrow: arr };
    }
    // 3. Entity +attr button, attr rows, and entity box
    for (const node of scene.entityNodes.values()) {
      if (node.addAttrBtn && inBox(wx, wy, node.addAttrBtn, 1)) return { kind: "btn-add-attr", schema: node.schema, entity: node.entity, node };
      for (const attr of node.attrs) {
        if (inBox(wx, wy, attr.box, 1)) return { kind: "attr", schema: node.schema, entity: node.entity, name: attr.name, attr, node };
      }
      if (wx >= node.x - node.w / 2 && wx <= node.x + node.w / 2 && wy >= node.y - node.h / 2 && wy <= node.y + node.h / 2) {
        return { kind: "entity", schema: node.schema, entity: node.entity, node };
      }
    }
    // 4. Equation pills
    for (const eb of scene.eqBadges) {
      if (inBox(wx, wy, eb.box, 1)) return { kind: "equation", schema: eb.schema, name: eb.eq.name, eq: eb.eq };
    }
    // 5. FK arrow labels & curves
    for (const arr of scene.fkArrows) {
      if (inBox(wx, wy, arr.labelBox, 3)) return { kind: "fk", schema: arr.schema, name: arr.fk.name, fk: arr.fk, arrow: arr };
      if (arr.loop) {
        const d = Math.abs(Math.hypot((wx - arr.cx) / 0.9, wy - arr.cy) - arr.r);
        if (d <= 8) return { kind: "fk", schema: arr.schema, name: arr.fk.name, fk: arr.fk, arrow: arr };
      } else {
        if (distToQuadBezier(wx, wy, arr.s, arr.cp, arr.e) <= 8) {
          return { kind: "fk", schema: arr.schema, name: arr.fk.name, fk: arr.fk, arrow: arr };
        }
      }
    }
    // 6. Mapping badges & inter-schema arrows
    for (const mb of scene.mappingBadges) {
      if (inBox(wx, wy, mb.box, 2)) return { kind: "mapping", mapping: mb.mapping.name, mp: mb.mapping };
    }
    for (const ma of scene.mappingArrows) {
      if (distToQuadBezier(wx, wy, ma.s, ma.cp, ma.e) <= 8) {
        return { kind: "mapping-arrow", mapping: ma.mapping.name, srcEntity: ma.srcEntity, dstEntity: ma.dstEntity };
      }
    }
    // 7. Schema frames (header or inside)
    for (const { schema, frame } of scene.schemas) {
      if (inBox(wx, wy, frame)) {
        const inHeader = wy <= frame.y + 34;
        return { kind: "schema", schema: schema.name, frame, inHeader };
      }
    }
    return { kind: "canvas" };
  }

  // --------------------------------------------------------------------------- Canvas Interactive Controller

  class CanvasEditor {
    constructor(canvas, overlayEl, opts = {}) {
      this.canvas = canvas;
      this.overlayEl = overlayEl;
      this.getText = opts.getText || (() => "");
      this.setText = opts.setText || (() => {});
      this.onSelectionChange = opts.onSelectionChange || (() => {});
      this.onToolChange = opts.onToolChange || (() => {});
      this.onLineFocus = opts.onLineFocus || (() => {});
      this.onOpenMigrate = opts.onOpenMigrate || (() => {});

      this.active = false;
      this.tool = "select"; // select | fk | eq | mapping
      this.selection = null;
      this.hover = null;
      this.zoom = 1;
      this.panX = 0;
      this.panY = 0;
      this.layoutKey = "default";
      this.layoutState = { frames: {}, entities: {} };
      this.parsed = parseSource("");
      this.scene = buildScene(this.parsed, this.layoutState);

      this.dragState = null;
      this.spaceHeld = false;
      this.eqBuilder = null; // { schema, side: "lhs"|"rhs", lhs: [], rhs: [], startEntity, curEntity }
      this.mapPathBuilder = null; // { mapping, kind, key, targetSchema, startEntity, curEntity, wantCod, steps: [] }
      this.fkPendingSrc = null; // keyboard FK source { schema, entity }
      this.popoverOpen = false;
      this._cachedTransform = { w: 480, h: 300, baseScale: 0.48, dpr: 1 };

      this._bindEvents();
    }

    setStorageKey(key) {
      this.layoutKey = key || "default";
      try {
        const raw = localStorage.getItem("qnb:catedit:layout:" + this.layoutKey);
        this.layoutState = raw ? JSON.parse(raw) : { frames: {}, entities: {} };
      } catch {
        this.layoutState = { frames: {}, entities: {} };
      }
      this.rebuild();
    }

    _saveLayout() {
      try {
        localStorage.setItem("qnb:catedit:layout:" + this.layoutKey, JSON.stringify(this.layoutState));
      } catch { /* ignore */ }
    }

    setActive(flag) {
      this.active = Boolean(flag);
      if (!this.active) {
        this.closePopover();
        this.eqBuilder = null;
        this.mapPathBuilder = null;
        this.fkPendingSrc = null;
        this.dragState = null;
      } else {
        this.syncFromText(this.getText());
        this.draw();
      }
    }

    setTool(tool) {
      this.tool = tool;
      if (tool !== "eq") this.eqBuilder = null;
      if (tool !== "mapping") this.mapPathBuilder = null;
      if (tool !== "fk") this.fkPendingSrc = null;
      this.onToolChange(tool);
      this.renderEqBanner();
      this.draw();
    }

    fitView() {
      // Fit every frame (schemas, categories) into the view, never zooming in past 1.
      this.zoom = 1;
      this.panX = 0;
      this.panY = 0;
      const frames = this.scene.schemas.map((x) => x.frame);
      if (frames.length) {
        const x0 = Math.min(...frames.map((f) => f.x)) - 20;
        const y0 = Math.min(...frames.map((f) => f.y)) - 20;
        const x1 = Math.max(...frames.map((f) => f.x + f.w)) + 20;
        const y1 = Math.max(...frames.map((f) => f.y + f.h)) + 20;
        const m = this._metrics();
        this.zoom = Math.max(0.45, Math.min(1, (m.w / m.baseScale) / (x1 - x0), (m.h / m.baseScale) / (y1 - y0)));
        const scale = m.baseScale * this.zoom;
        this.panX = -(((x0 + x1) / 2) - 500) * scale;
        this.panY = -(((y0 + y1) / 2) - 300) * scale;
      }
      this.draw();
    }

    syncFromText(text) {
      this.parsed = parseSource(text);
      this.rebuild();
    }

    rebuild() {
      this.scene = buildScene(this.parsed, this.layoutState);
      if (this.selection) {
        const sel = this.selection;
        const sc = this.parsed.frames.find((s) => s.name === sel.schema);
        if (sel.kind === "schema" && !sc) this.selection = null;
        else if (sel.kind === "entity" && (!sc || !sc.entities.includes(sel.entity))) this.selection = null;
        else if (sel.kind === "fk" && (!sc || !sc.fks.some((f) => f.name === sel.name))) this.selection = null;
        else if (sel.kind === "attr" && (!sc || !sc.attrs.some((a) => a.name === sel.name))) this.selection = null;
        else if (sel.kind === "equation" && (!sc || !sc.equations.some((e) => e.name === sel.name))) this.selection = null;
        else if (sel.kind === "mapping" && !this.parsed.mappings.some((m) => m.name === sel.mapping)) this.selection = null;
      }
      this.onSelectionChange(this.selection, this.parsed);
      if (this.active) this.draw();
    }

    applyMutation(action) {
      const res = mutate(this.getText(), action);
      if (res.error) {
        this.showToast(res.error, true);
        return false;
      }
      if (res.select !== undefined) this.selection = res.select;
      if (typeof res.text === "string" && res.text !== this.getText()) {
        this.setText(res.text);
      }
      this.syncFromText(res.text ?? this.getText());
      return res;
    }

    showToast(msg, isError = false) {
      if (!this.overlayEl) return;
      let toast = this.overlayEl.querySelector(".catedit-toast");
      if (!toast) {
        toast = document.createElement("div");
        toast.className = "catedit-toast";
        this.overlayEl.append(toast);
      }
      toast.textContent = msg;
      toast.classList.toggle("error", Boolean(isError));
      toast.hidden = false;
      clearTimeout(this._toastTimer);
      this._toastTimer = setTimeout(() => { toast.hidden = true; }, 3200);
    }

    _metrics() {
      const rect = this.canvas.getBoundingClientRect();
      const w = Math.max(300, rect.width || 480);
      const h = Math.max(240, rect.height || 300);
      const baseScale = Math.min(w / 1000, h / 600);
      const dpr = window.devicePixelRatio || 1;
      this._cachedTransform = { w, h, baseScale, dpr, rect };
      return this._cachedTransform;
    }

    screenToWorld(clientX, clientY) {
      const m = this._metrics();
      const sx = clientX - m.rect.left;
      const sy = clientY - m.rect.top;
      const scale = m.baseScale * this.zoom;
      return {
        sx, sy,
        x: (sx - (m.w / 2 + this.panX)) / scale + 500,
        y: (sy - (m.h / 2 + this.panY)) / scale + 300,
      };
    }

    worldToScreen(wx, wy) {
      const m = this._metrics();
      const scale = m.baseScale * this.zoom;
      return {
        x: (wx - 500) * scale + (m.w / 2 + this.panX),
        y: (wy - 300) * scale + (m.h / 2 + this.panY),
      };
    }

    _select(hit) {
      if (!hit || hit.kind === "canvas") {
        this.selection = null;
      } else if (hit.kind === "schema") {
        this.selection = { kind: "schema", schema: hit.schema };
        const sc = this.parsed.frames.find((s) => s.name === hit.schema);
        if (sc) this.onLineFocus(sc.line);
      } else if (hit.kind === "entity" || hit.kind === "port") {
        this.selection = { kind: "entity", schema: hit.schema, entity: hit.entity };
        if (hit.node?.line) this.onLineFocus(hit.node.line);
      } else if (hit.kind === "attr") {
        this.selection = { kind: "attr", schema: hit.schema, entity: hit.entity, name: hit.name };
        if (hit.attr?.line) this.onLineFocus(hit.attr.line);
      } else if (hit.kind === "fk") {
        this.selection = { kind: "fk", schema: hit.schema, name: hit.name };
        if (hit.fk?.line) this.onLineFocus(hit.fk.line);
      } else if (hit.kind === "equation") {
        this.selection = { kind: "equation", schema: hit.schema, name: hit.name };
        if (hit.eq?.line) this.onLineFocus(hit.eq.line);
      } else if (hit.kind === "mapping" || hit.kind === "mapping-arrow") {
        this.selection = { kind: "mapping", mapping: hit.mapping, srcEntity: hit.srcEntity };
        const mp = this.parsed.mappings.find((m) => m.name === hit.mapping);
        if (mp) this.onLineFocus(mp.line);
      }
      this.onSelectionChange(this.selection, this.parsed);
    }

    // ------------------------------------------------------------------------- Popovers & Eq Builder

    closePopover() {
      this.popoverOpen = false;
      if (!this.overlayEl) return;
      const box = this.overlayEl.querySelector(".catedit-popover");
      if (box) box.remove();
    }

    openPopover(wx, wy, title, fields, onSubmit) {
      if (!this.overlayEl) return;
      this.closePopover();
      this.popoverOpen = true;
      const box = document.createElement("form");
      box.className = "catedit-popover";
      const head = document.createElement("div");
      head.className = "catedit-pop-head";
      head.textContent = title;
      const closeBtn = document.createElement("button");
      closeBtn.type = "button";
      closeBtn.className = "catedit-pop-close";
      closeBtn.textContent = "×";
      closeBtn.onclick = () => { this.closePopover(); this.canvas.focus(); };
      head.append(closeBtn);
      box.append(head);

      const inputs = {};
      for (const f of fields) {
        const label = document.createElement("label");
        label.className = "catedit-pop-field";
        const span = document.createElement("span");
        span.textContent = f.label;
        let ctrl;
        if (f.type === "select") {
          ctrl = document.createElement("select");
          for (const opt of f.options || []) {
            const o = document.createElement("option");
            o.value = opt;
            o.textContent = opt;
            if (opt === f.value) o.selected = true;
            ctrl.append(o);
          }
        } else {
          ctrl = document.createElement("input");
          ctrl.type = "text";
          ctrl.value = f.value ?? "";
          ctrl.placeholder = f.placeholder || "";
          ctrl.spellcheck = false;
        }
        inputs[f.key] = ctrl;
        label.append(span, ctrl);
        box.append(label);
      }

      const errEl = document.createElement("div");
      errEl.className = "catedit-pop-err";
      errEl.hidden = true;
      box.append(errEl);

      const actions = document.createElement("div");
      actions.className = "catedit-pop-actions";
      const ok = document.createElement("button");
      ok.type = "submit";
      ok.className = "primary";
      ok.textContent = "적용 (Enter)";
      const cancel = document.createElement("button");
      cancel.type = "button";
      cancel.textContent = "취소";
      cancel.onclick = () => { this.closePopover(); this.canvas.focus(); };
      actions.append(cancel, ok);
      box.append(actions);

      box.addEventListener("keydown", (e) => {
        e.stopPropagation();
        if (e.key === "Escape") {
          e.preventDefault();
          this.closePopover();
          this.canvas.focus();
        }
      });

      box.onsubmit = (e) => {
        e.preventDefault();
        const vals = {};
        for (const [k, ctrl] of Object.entries(inputs)) vals[k] = ctrl.value;
        const msg = onSubmit(vals);
        if (typeof msg === "string" && msg) {
          errEl.textContent = msg;
          errEl.hidden = false;
          return;
        }
        this.closePopover();
        this.canvas.focus();
      };

      const m = this._metrics();
      const sp = this.worldToScreen(wx, wy);
      box.style.left = `${Math.max(8, Math.min(m.w - 245, sp.x - 110))}px`;
      box.style.top = `${Math.max(8, Math.min(m.h - 190, sp.y + 10))}px`;
      this.overlayEl.append(box);
      const firstInput = Object.values(inputs)[0];
      if (firstInput) {
        firstInput.focus();
        if (firstInput.select) firstInput.select();
      }
    }

    startEqBuilder(schemaName, startEntity = null) {
      const sc = this.parsed.frames.find((s) => s.name === schemaName);
      if (!sc) return;
      this.tool = "eq";
      this.onToolChange("eq");
      this.eqBuilder = {
        schema: sc.name,
        side: "lhs",
        lhs: [],
        rhs: [],
        startEntity: startEntity || null,
        curEntity: startEntity || null,
      };
      this.renderEqBanner();
      this.draw();
    }

    eqAppendArrow(fkOrAttr) {
      const eb = this.eqBuilder;
      if (!eb) return;
      if (!eb.startEntity) {
        eb.startEntity = fkOrAttr.src;
        eb.curEntity = fkOrAttr.dst;
      } else if (!eb.lhs.length && !eb.rhs.length && eb.side === "lhs") {
        if (fkOrAttr.src !== eb.startEntity) return;
        eb.curEntity = fkOrAttr.dst;
      } else if (eb.curEntity !== fkOrAttr.src) {
        this.showToast(`\`${fkOrAttr.name}\`의 출발(${fkOrAttr.src})이 현재 도착(${eb.curEntity})과 다릅니다.`, true);
        return;
      } else {
        eb.curEntity = fkOrAttr.dst;
      }
      eb[eb.side].push(fkOrAttr.name);
      this.renderEqBanner();
      this.draw();
    }

    eqSwitchSide() {
      const eb = this.eqBuilder;
      if (!eb || !eb.startEntity) return;
      eb.side = eb.side === "lhs" ? "rhs" : "lhs";
      const sc = this.parsed.frames.find((s) => s.name === eb.schema);
      const activeList = eb[eb.side];
      let cur = eb.startEntity;
      if (sc) {
        for (const name of activeList) {
          const fk = sc.fks.find((f) => f.name === name);
          const attr = sc.attrs.find((a) => a.name === name);
          if (fk) cur = fk.dst;
          else if (attr) cur = attr.type;
        }
      }
      eb.curEntity = cur;
      this.renderEqBanner();
      this.draw();
    }

    eqStepBack() {
      const eb = this.eqBuilder;
      if (!eb) return;
      const activeList = eb[eb.side];
      if (activeList.length) activeList.pop();
      const sc = this.parsed.frames.find((s) => s.name === eb.schema);
      let cur = eb.startEntity;
      if (sc) {
        for (const name of activeList) {
          const fk = sc.fks.find((f) => f.name === name);
          const attr = sc.attrs.find((a) => a.name === name);
          if (fk) cur = fk.dst;
          else if (attr) cur = attr.type;
        }
      }
      eb.curEntity = cur;
      this.renderEqBanner();
      this.draw();
    }

    eqCommit() {
      const eb = this.eqBuilder;
      if (!eb || !eb.startEntity) {
        this.showToast("먼저 스키마의 화살표나 대상을 선택해 경로를 만드세요.", true);
        return;
      }
      const lhsText = buildPathExpr(eb.lhs, eb.startEntity);
      const rhsText = buildPathExpr(eb.rhs, eb.startEntity);
      const sc = this.parsed.frames.find((s) => s.name === eb.schema);
      const check = validateEquation(sc, lhsText, rhsText);
      if (!check.valid) {
        this.showToast(check.error, true);
        return;
      }
      const frame = this.scene.schemas.find((s) => s.schema.name === eb.schema)?.frame || { x: 420, y: 260, w: 0, h: 0 };
      const used = schemaUsedNames(sc);
      const defaultName = freshName("eq", used);
      this.openPopover(frame.x + frame.w / 2, frame.y + frame.h / 2, "경로 등식 저장", [
        { key: "name", label: "등식 이름", value: defaultName },
        { key: "lhs", label: "좌변", value: lhsText },
        { key: "rhs", label: "우변", value: rhsText },
      ], (vals) => {
        const res = this.applyMutation({
          type: "addEquation", schema: eb.schema, name: vals.name, lhsText: vals.lhs, rhsText: vals.rhs,
        });
        if (!res) return "등식을 추가할 수 없습니다.";
        this.eqBuilder = null;
        this.setTool("select");
      });
    }

    startMapPathBuilder(mappingName, kind, key) {
      const mp = this.parsed.mappings.find((m) => m.name === mappingName);
      const srcSc = mp && this.parsed.frames.find((s) => s.name === mp.source);
      const tgtSc = mp && this.parsed.frames.find((s) => s.name === mp.target);
      if (!mp || !srcSc || !tgtSc) return;
      const entMap = effectiveMappingEntities(mp, srcSc, tgtSc);
      const item = kind === "fk" ? srcSc.fks.find((f) => f.name === key) : srcSc.attrs.find((a) => a.name === key);
      if (!item) return;
      const startEntity = entMap.get(item.src);
      const wantCod = kind === "fk" ? entMap.get(item.dst) : item.type;
      if (!startEntity || !wantCod) {
        this.showToast("먼저 양끝 대상(entity)의 대응을 지정하세요.", true);
        return;
      }
      this.eqBuilder = null;
      this.tool = "mapping";
      this.onToolChange("mapping");
      this.mapPathBuilder = {
        mapping: mp.name,
        kind,
        key,
        targetSchema: tgtSc.name,
        startEntity,
        curEntity: startEntity,
        wantCod,
        steps: [],
      };
      this.renderEqBanner();
      this.draw();
      this.canvas?.focus();
    }

    mapPathAppend(item) {
      const mb = this.mapPathBuilder;
      if (!mb) return;
      if (item.src !== mb.curEntity) {
        this.showToast(`\`${item.name}\`의 출발(${item.src})이 현재 위치(${mb.curEntity})와 다릅니다.`, true);
        return;
      }
      if (mb.kind === "fk" && item.kind === "attr") {
        this.showToast("외래 키의 상에는 속성으로 갈 수 없습니다.", true);
        return;
      }
      mb.steps.push(item.name);
      mb.curEntity = item.dst;
      this.renderEqBanner();
      this.draw();
    }

    mapPathStepBack() {
      const mb = this.mapPathBuilder;
      if (!mb || !mb.steps.length) return;
      mb.steps.pop();
      const sc = this.parsed.frames.find((s) => s.name === mb.targetSchema);
      let cur = mb.startEntity;
      if (sc) {
        for (const name of mb.steps) {
          const fk = sc.fks.find((f) => f.name === name);
          const attr = sc.attrs.find((a) => a.name === name);
          if (fk) cur = fk.dst;
          else if (attr) cur = attr.type;
        }
      }
      mb.curEntity = cur;
      this.renderEqBanner();
      this.draw();
    }

    mapPathCommit() {
      const mb = this.mapPathBuilder;
      if (!mb) return;
      const expr = buildPathExpr(mb.steps, mb.startEntity);
      const res = this.applyMutation({
        type: "setMappingArrow",
        mapping: mb.mapping,
        kind: mb.kind,
        key: mb.key,
        pathText: expr,
      });
      if (!res) return;
      this.mapPathBuilder = null;
      this.setTool("select");
    }

    renderEqBanner() {
      if (!this.overlayEl) return;
      let banner = this.overlayEl.querySelector(".catedit-eq-banner");
      if (!this.eqBuilder && !this.mapPathBuilder) {
        if (banner) banner.remove();
        return;
      }
      if (!banner) {
        banner = document.createElement("div");
        banner.className = "catedit-eq-banner";
        this.overlayEl.append(banner);
      }
      if (this.mapPathBuilder) {
        const mb = this.mapPathBuilder;
        const pathStr = buildPathExpr(mb.steps, mb.startEntity);
        banner.replaceChildren();
        const title = document.createElement("span");
        title.className = "catedit-eq-title";
        title.textContent = `함자 경로 (${mb.mapping}(${mb.key}) : ${mb.startEntity} → ${mb.wantCod}): `;
        const codeEl = document.createElement("code");
        codeEl.className = "active";
        codeEl.textContent = pathStr;
        const btnBack = document.createElement("button");
        btnBack.type = "button";
        btnBack.textContent = "되돌리기 (⌫)";
        btnBack.onclick = () => this.mapPathStepBack();
        const btnSave = document.createElement("button");
        btnSave.type = "button";
        btnSave.className = "primary";
        btnSave.textContent = "경로 확정 (↵)";
        btnSave.onclick = () => this.mapPathCommit();
        const btnCancel = document.createElement("button");
        btnCancel.type = "button";
        btnCancel.textContent = "취소";
        btnCancel.onclick = () => { this.mapPathBuilder = null; this.setTool("select"); };
        banner.append(title, codeEl, btnBack, btnSave, btnCancel);
        return;
      }
      const eb = this.eqBuilder;
      const lhsStr = eb.startEntity ? buildPathExpr(eb.lhs, eb.startEntity) : "(화살표 클릭)";
      const rhsStr = eb.startEntity ? buildPathExpr(eb.rhs, eb.startEntity) : "(우변 대기)";
      banner.replaceChildren();
      const title = document.createElement("span");
      title.className = "catedit-eq-title";
      title.textContent = `경로 등식 (${eb.schema}): `;
      const lCode = document.createElement("code");
      lCode.className = eb.side === "lhs" ? "active" : "";
      lCode.textContent = lhsStr;
      const eqSpan = document.createElement("span");
      eqSpan.textContent = " = ";
      const rCode = document.createElement("code");
      rCode.className = eb.side === "rhs" ? "active" : "";
      rCode.textContent = rhsStr;

      const btnSide = document.createElement("button");
      btnSide.type = "button";
      btnSide.textContent = eb.side === "lhs" ? "우변 입력 (=)" : "좌변 입력 (=)";
      btnSide.onclick = () => this.eqSwitchSide();

      const btnBack = document.createElement("button");
      btnBack.type = "button";
      btnBack.textContent = "되돌리기 (⌫)";
      btnBack.onclick = () => this.eqStepBack();

      const btnSave = document.createElement("button");
      btnSave.type = "button";
      btnSave.className = "primary";
      btnSave.textContent = "확정 (↵)";
      btnSave.onclick = () => this.eqCommit();

      const btnCancel = document.createElement("button");
      btnCancel.type = "button";
      btnCancel.textContent = "취소";
      btnCancel.onclick = () => { this.eqBuilder = null; this.setTool("select"); };

      banner.append(title, lCode, eqSpan, rCode, btnSide, btnBack, btnSave, btnCancel);
    }

    // ------------------------------------------------------------------------- Popover helpers for items

    editSelectionPopover() {
      const sel = this.selection;
      if (!sel) return;
      const sc = sel.schema ? this.parsed.frames.find((s) => s.name === sel.schema) : null;
      const words = kindWords(sc);
      if (sel.kind === "schema" && sc) {
        const f = this.scene.schemas.find((x) => x.schema.name === sc.name)?.frame || { x: 200, y: 120 };
        this.openPopover(f.x + 80, f.y + 24, `${words.frame} 이름 변경`, [
          { key: "name", label: `${words.frame} 이름`, value: sc.name },
        ], (vals) => {
          const ok = this.applyMutation({ type: "renameSchema", schema: sc.name, newName: vals.name });
          if (!ok) return "이름을 바꿀 수 없습니다.";
        });
      } else if (sel.kind === "entity" && sc) {
        const node = this.scene.entityNodes.get(`${sc.name}.${sel.entity}`);
        this.openPopover(node?.x || 300, node?.y || 240, `${words.node} 이름 변경`, [
          { key: "name", label: `${words.node} 이름`, value: sel.entity },
        ], (vals) => {
          const ok = this.applyMutation({ type: "renameEntity", schema: sc.name, entity: sel.entity, newName: vals.name });
          if (!ok) return "이름을 바꿀 수 없습니다.";
        });
      } else if (sel.kind === "fk" && sc) {
        const fk = sc.fks.find((f) => f.name === sel.name);
        const arr = this.scene.fkArrows.find((a) => a.schema === sc.name && a.fk.name === sel.name);
        if (!fk) return;
        const fields = [
          { key: "name", label: `${words.arrow} 이름`, value: fk.name },
          { key: "src", label: "출발", type: "select", options: sc.entities, value: fk.src },
          { key: "dst", label: "도착", type: "select", options: sc.entities, value: fk.dst },
        ];
        this.openPopover(arr?.cx || 350, arr?.cy || 260, `${words.arrow} 편집`, fields, (vals) => {
          const ok = this.applyMutation({
            type: "updateFk", schema: sc.name, name: fk.name, newName: vals.name, src: vals.src, dst: vals.dst,
          });
          if (!ok) return "외래 키를 수정할 수 없습니다.";
        });
      } else if (sel.kind === "attr" && sc) {
        const attr = sc.attrs.find((a) => a.name === sel.name);
        const node = this.scene.entityNodes.get(`${sc.name}.${sel.entity}`);
        if (!attr) return;
        this.openPopover(node?.x || 320, node?.y || 260, "속성(Attribute) 편집", [
          { key: "name", label: "속성 이름", value: attr.name },
          { key: "type", label: "값 타입", type: "select", options: TYPES, value: attr.type },
        ], (vals) => {
          const ok = this.applyMutation({
            type: "updateAttr", schema: sc.name, name: attr.name, newName: vals.name, attrType: vals.type,
          });
          if (!ok) return "속성을 수정할 수 없습니다.";
        });
      } else if (sel.kind === "equation" && sc) {
        const eq = sc.equations.find((e) => e.name === sel.name);
        const f = this.scene.schemas.find((x) => x.schema.name === sc.name)?.frame || { x: 300, y: 300, w: 300, h: 300 };
        if (!eq) return;
        this.openPopover(f.x + f.w / 2, f.y + f.h - 40, `${words.eq} 편집`, [
          { key: "name", label: "등식 이름", value: eq.name },
          { key: "lhs", label: "좌변 경로", value: eq.lhsText },
          { key: "rhs", label: "우변 경로", value: eq.rhsText },
        ], (vals) => {
          const ok = this.applyMutation({
            type: "updateEquation", schema: sc.name, name: eq.name, newName: vals.name, lhsText: vals.lhs, rhsText: vals.rhs,
          });
          if (!ok) return "경로 등식을 수정할 수 없습니다.";
        });
      }
    }

    deleteSelection() {
      const sel = this.selection;
      if (!sel) return;
      if (sel.kind === "schema") this.applyMutation({ type: "deleteSchema", schema: sel.schema });
      else if (sel.kind === "entity") this.applyMutation({ type: "deleteEntity", schema: sel.schema, entity: sel.entity });
      else if (sel.kind === "fk") this.applyMutation({ type: "deleteFk", schema: sel.schema, name: sel.name });
      else if (sel.kind === "attr") this.applyMutation({ type: "deleteAttr", schema: sel.schema, name: sel.name });
      else if (sel.kind === "equation") this.applyMutation({ type: "deleteEquation", schema: sel.schema, name: sel.name });
      else if (sel.kind === "mapping") this.applyMutation({ type: "deleteMapping", name: sel.mapping });
    }

    promptAddFk(schemaName, src, dst, wx, wy) {
      const sc = this.parsed.frames.find((s) => s.name === schemaName);
      if (!sc) return;
      const words = kindWords(sc);
      const base = { schema: "fk", category: "f" }[sc.kind || "schema"];
      const used = sc.kind && sc.kind !== "schema" ? generalUsedNames(this.parsed) : schemaUsedNames(sc);
      const fields = [{ key: "name", label: `${words.arrow} 이름`, value: freshName(base, used) }];
      this.openPopover(wx, wy, `새 ${words.arrow} (${src} → ${dst})`, fields, (vals) => {
        const ok = this.applyMutation({ type: "addFk", schema: schemaName, src, dst, name: vals.name });
        if (!ok) return "외래 키를 추가할 수 없습니다.";
      });
    }

    promptAddAttr(schemaName, entity, wx, wy) {
      const sc = this.parsed.frames.find((s) => s.name === schemaName);
      if (!sc) return;
      const defName = freshName("attr", schemaUsedNames(sc));
      this.openPopover(wx, wy, `${entity}에 속성 추가`, [
        { key: "name", label: "속성 이름", value: defName },
        { key: "type", label: "값 타입", type: "select", options: TYPES, value: "String" },
      ], (vals) => {
        const ok = this.applyMutation({ type: "addAttr", schema: schemaName, entity, name: vals.name, attrType: vals.type });
        if (!ok) return "속성을 추가할 수 없습니다.";
      });
    }

    promptAddEntity(schemaName, wx, wy) {
      const sc = this.parsed.frames.find((s) => s.name === schemaName);
      if (!sc) return;
      const words = kindWords(sc);
      const base = { schema: "Entity", category: "X" }[sc.kind || "schema"];
      const defName = freshName(base, sc.kind && sc.kind !== "schema" ? generalUsedNames(this.parsed) : schemaUsedNames(sc));
      this.openPopover(wx, wy, `${schemaName}에 ${words.node} 추가`, [
        { key: "name", label: `${words.node} 이름`, value: defName },
      ], (vals) => {
        const res = this.applyMutation({ type: "addEntity", schema: schemaName, name: vals.name });
        if (!res) return "대상을 추가할 수 없습니다.";
        this.layoutState.entities[`${schemaName}.${res.newEntity}`] = { x: wx, y: wy };
        this._saveLayout();
        this.rebuild();
      });
    }

    promptAddSchema(wx, wy) {
      const used = new Set(this.parsed.frames.map((s) => s.name));
      const KINDS = { "DB 스키마": "schema", "일반 범주": "category" };
      const preset = this.nextFrameKind || "schema";
      this.nextFrameKind = null;
      const label = Object.keys(KINDS).find((k) => KINDS[k] === preset);
      const defName = freshName({ schema: "S", category: "C" }[preset], new Set([...used, ...generalUsedNames(this.parsed)]));
      this.openPopover(wx, wy, "새 범주 추가", [
        { key: "kind", label: "종류", type: "select", options: Object.keys(KINDS), value: label },
        { key: "name", label: "이름", value: defName },
        { key: "entity", label: "첫 대상 (DB 스키마일 때)", value: "Entity1" },
      ], (vals) => {
        const kind = KINDS[vals.kind] || "schema";
        const res = this.applyMutation({ type: "addSchema", kind, name: vals.name, entity: vals.entity });
        if (!res) return "스키마를 추가할 수 없습니다.";
        if (this.parsed.frames.length > 1) {
          this.layoutState.frames[res.newSchema] = { x: wx - 160, y: wy - 40, w: 360, h: 420 };
          this._saveLayout();
          this.rebuild();
        }
      });
    }

    // ------------------------------------------------------------------------- Mouse & Keyboard Events

    _bindEvents() {
      const c = this.canvas;
      c.addEventListener("pointerdown", (e) => {
        if (!this.active) return;
        c.focus();
        if (this.popoverOpen) return;
        const w = this.screenToWorld(e.clientX, e.clientY);
        const hit = hitTestScene(this.scene, w.x, w.y);

        // Middle click or Space+drag always pans.
        if (e.button === 1 || this.spaceHeld) {
          this.dragState = { mode: "pan", sx: e.clientX, sy: e.clientY, px: this.panX, py: this.panY };
          c.setPointerCapture(e.pointerId);
          return;
        }

        // Mapping path assembly clicks
        if (this.mapPathBuilder && hit.schema === this.mapPathBuilder.targetSchema) {
          if (hit.kind === "fk") {
            this.mapPathAppend({ kind: "fk", name: hit.fk.name, src: hit.fk.src, dst: hit.fk.dst });
            return;
          }
          if (hit.kind === "attr") {
            this.mapPathAppend({ kind: "attr", name: hit.attr.name, src: hit.attr.src, dst: hit.attr.type });
            return;
          }
        }

        // Equation path assembly clicks
        if (this.tool === "eq") {
          if (!this.eqBuilder && hit.schema) this.startEqBuilder(hit.schema, hit.entity || null);
          const eb = this.eqBuilder;
          if (eb && hit.schema === eb.schema) {
            if (hit.kind === "fk") {
              this.eqAppendArrow({ kind: "fk", name: hit.fk.name, src: hit.fk.src, dst: hit.fk.dst });
              return;
            }
            if (hit.kind === "attr") {
              this.eqAppendArrow({ kind: "attr", name: hit.attr.name, src: hit.attr.src, dst: hit.attr.type });
              return;
            }
            if (hit.kind === "entity" && !eb.startEntity) {
              eb.startEntity = hit.entity;
              eb.curEntity = hit.entity;
              this.renderEqBanner();
              this.draw();
              return;
            }
          }
        }

        // Header buttons
        if (hit.kind === "btn-add-entity") {
          this.promptAddEntity(hit.schema, hit.frame.x + hit.frame.w / 2, hit.frame.y + hit.frame.h / 2);
          return;
        }
        if (hit.kind === "btn-add-eq") {
          this.startEqBuilder(hit.schema);
          return;
        }
        if (hit.kind === "btn-add-attr") {
          this.promptAddAttr(hit.schema, hit.entity, hit.node.x, hit.node.y + hit.node.h / 2);
          return;
        }

        this._select(hit);

        // Start port wire or Shift+drag FK/Mapping connection
        if (hit.kind === "port" || ((hit.kind === "entity") && (e.shiftKey || this.tool === "fk" || this.tool === "mapping"))) {
          this.dragState = {
            mode: "connect",
            srcSchema: hit.schema,
            srcEntity: hit.entity,
            x: w.x,
            y: w.y,
          };
          c.setPointerCapture(e.pointerId);
          this.draw();
          return;
        }

        if (hit.kind === "entity") {
          this.dragState = {
            mode: "entity",
            schema: hit.schema,
            entity: hit.entity,
            startWx: w.x,
            startWy: w.y,
            origX: hit.node.x,
            origY: hit.node.y,
          };
          c.setPointerCapture(e.pointerId);
          this.draw();
          return;
        }

        if (hit.kind === "schema" && hit.inHeader) {
          this.dragState = {
            mode: "frame",
            schema: hit.schema,
            startWx: w.x,
            startWy: w.y,
            origX: hit.frame.x,
            origY: hit.frame.y,
            origEnts: Object.fromEntries(
              [...this.scene.entityNodes.values()]
                .filter((n) => n.schema === hit.schema)
                .map((n) => [n.key, { x: n.x, y: n.y }]),
            ),
          };
          c.setPointerCapture(e.pointerId);
          this.draw();
          return;
        }

        // Background pan
        this.dragState = { mode: "pan", sx: e.clientX, sy: e.clientY, px: this.panX, py: this.panY };
        c.setPointerCapture(e.pointerId);
        this.draw();
      });

      c.addEventListener("pointermove", (e) => {
        if (!this.active) return;
        const w = this.screenToWorld(e.clientX, e.clientY);
        if (!this.dragState) {
          const prevHover = this.hover;
          this.hover = hitTestScene(this.scene, w.x, w.y);
          if (prevHover?.kind !== this.hover?.kind || prevHover?.entity !== this.hover?.entity || prevHover?.name !== this.hover?.name) {
            c.style.cursor = this.hover.kind === "port" ? "crosshair"
              : (this.hover.kind === "entity" || (this.hover.kind === "schema" && this.hover.inHeader)) ? "move"
              : (this.hover.kind.startsWith("btn-") || this.hover.kind === "fk" || this.hover.kind === "attr" || this.hover.kind === "equation" || this.hover.kind === "mapping") ? "pointer"
              : "grab";
            this.draw();
          }
          return;
        }
        if (this.dragState.mode === "pan") {
          this.panX = this.dragState.px + (e.clientX - this.dragState.sx);
          this.panY = this.dragState.py + (e.clientY - this.dragState.sy);
          this.draw();
        } else if (this.dragState.mode === "entity") {
          const dx = w.x - this.dragState.startWx;
          const dy = w.y - this.dragState.startWy;
          const key = `${this.dragState.schema}.${this.dragState.entity}`;
          this.layoutState.entities[key] = {
            x: Math.round(this.dragState.origX + dx),
            y: Math.round(this.dragState.origY + dy),
          };
          this.scene = buildScene(this.parsed, this.layoutState);
          this.draw();
        } else if (this.dragState.mode === "frame") {
          const dx = w.x - this.dragState.startWx;
          const dy = w.y - this.dragState.startWy;
          const f = this.scene.schemas.find((s) => s.schema.name === this.dragState.schema)?.frame;
          if (f) {
            this.layoutState.frames[this.dragState.schema] = {
              x: Math.round(this.dragState.origX + dx),
              y: Math.round(this.dragState.origY + dy),
              w: f.w,
              h: f.h,
            };
            for (const [k, orig] of Object.entries(this.dragState.origEnts)) {
              this.layoutState.entities[k] = { x: Math.round(orig.x + dx), y: Math.round(orig.y + dy) };
            }
            this.scene = buildScene(this.parsed, this.layoutState);
            this.draw();
          }
        } else if (this.dragState.mode === "connect") {
          this.dragState.x = w.x;
          this.dragState.y = w.y;
          this.hover = hitTestScene(this.scene, w.x, w.y);
          this.draw();
        }
      });

      const finishPointer = (e) => {
        if (!this.dragState) return;
        const ds = this.dragState;
        this.dragState = null;
        if (ds.mode === "entity" || ds.mode === "frame") {
          this._saveLayout();
        } else if (ds.mode === "connect") {
          const w = this.screenToWorld(e.clientX, e.clientY);
          const hit = hitTestScene(this.scene, w.x, w.y);
          if (hit.kind === "entity" || hit.kind === "port") {
            if (hit.schema === ds.srcSchema) {
              this.promptAddFk(ds.srcSchema, ds.srcEntity, hit.entity, w.x, w.y);
            } else {
              this.applyMutation({
                type: "setMappingEntity",
                source: ds.srcSchema,
                target: hit.schema,
                srcEntity: ds.srcEntity,
                dstEntity: hit.entity,
              });
            }
          }
        }
        this.draw();
      };
      c.addEventListener("pointerup", finishPointer);
      c.addEventListener("pointercancel", finishPointer);

      c.addEventListener("dblclick", (e) => {
        if (!this.active) return;
        const w = this.screenToWorld(e.clientX, e.clientY);
        const hit = hitTestScene(this.scene, w.x, w.y);
        if (hit.kind === "entity" || hit.kind === "fk" || hit.kind === "attr" || hit.kind === "equation" || (hit.kind === "schema" && hit.inHeader)) {
          this._select(hit);
          this.editSelectionPopover();
        } else if (hit.kind === "schema") {
          this.promptAddEntity(hit.schema, w.x, w.y);
        } else if (hit.kind === "canvas") {
          this.promptAddSchema(w.x, w.y);
        }
      });

      c.addEventListener("wheel", (e) => {
        if (!this.active) return;
        e.preventDefault();
        const factor = Math.exp(-e.deltaY * 0.0012);
        const nextZoom = Math.max(0.45, Math.min(2.8, this.zoom * factor));
        const m = this._metrics();
        const sx = e.clientX - m.rect.left;
        const sy = e.clientY - m.rect.top;
        const ratio = nextZoom / this.zoom;
        this.panX = sx - m.w / 2 - (sx - m.w / 2 - this.panX) * ratio;
        this.panY = sy - m.h / 2 - (sy - m.h / 2 - this.panY) * ratio;
        this.zoom = nextZoom;
        this.draw();
      }, { passive: false });

      c.addEventListener("keydown", (e) => {
        if (!this.active || this.popoverOpen) return;
        if (e.code === "Space") { this.spaceHeld = true; return; }
        const k = e.key;
        if (k === "Escape") {
          e.preventDefault();
          this.eqBuilder = null;
          this.mapPathBuilder = null;
          this.fkPendingSrc = null;
          this.setTool("select");
          return;
        }
        if (this.mapPathBuilder) {
          if (k === "Backspace") { e.preventDefault(); this.mapPathStepBack(); return; }
          if (k === "Enter") { e.preventDefault(); this.mapPathCommit(); return; }
        }
        if (k === "v" || k === "V") { e.preventDefault(); this.setTool("select"); return; }
        if (k === "0") { e.preventDefault(); this.fitView(); return; }
        if (k === "s" || k === "S") {
          e.preventDefault();
          this.promptAddSchema(500, 260);
          return;
        }
        if (k === "e" || k === "E") {
          e.preventDefault();
          const scName = this.selection?.schema || this.parsed.frames[0]?.name;
          if (scName) {
            const f = this.scene.schemas.find((s) => s.schema.name === scName)?.frame || { x: 400, y: 260, w: 0, h: 0 };
            this.promptAddEntity(scName, f.x + f.w / 2, f.y + f.h / 2);
          } else {
            this.promptAddSchema(500, 260);
          }
          return;
        }
        if (k === "a" || k === "A") {
          e.preventDefault();
          if (this.selection?.entity && this.selection?.schema) {
            const node = this.scene.entityNodes.get(`${this.selection.schema}.${this.selection.entity}`);
            this.promptAddAttr(this.selection.schema, this.selection.entity, node?.x || 400, node?.y || 260);
          } else {
            this.showToast("속성을 추가할 대상(entity)을 먼저 선택하세요.", true);
          }
          return;
        }
        if (k === "f" || k === "F") {
          e.preventDefault();
          if (this.selection?.entity && this.selection?.schema) {
            this.fkPendingSrc = { schema: this.selection.schema, entity: this.selection.entity };
            this.setTool("fk");
            this.showToast(`외래 키 출발: ${this.selection.entity} · Tab으로 도착 대상을 고른 뒤 Enter를 누르세요.`);
          } else {
            this.setTool("fk");
          }
          return;
        }
        if (k === "q" || k === "Q") {
          e.preventDefault();
          const scName = this.selection?.schema || this.parsed.frames[0]?.name;
          if (scName) this.startEqBuilder(scName, this.selection?.entity || null);
          return;
        }
        if (k === "m" || k === "M") {
          e.preventDefault();
          if (this.parsed.frames.length >= 2) {
            const s1 = this.parsed.frames[0].name;
            const s2 = this.parsed.frames[1].name;
            this.applyMutation({ type: "addMapping", source: s1, target: s2 });
          } else {
            this.onOpenMigrate();
          }
          return;
        }
        if (this.eqBuilder) {
          if (k === "=") { e.preventDefault(); this.eqSwitchSide(); return; }
          if (k === "i" || k === "I") {
            e.preventDefault();
            if (this.selection?.entity && !this.eqBuilder.startEntity) {
              this.eqBuilder.startEntity = this.selection.entity;
              this.eqBuilder.curEntity = this.selection.entity;
            }
            this.renderEqBanner();
            this.draw();
            return;
          }
          if (k === "Backspace") { e.preventDefault(); this.eqStepBack(); return; }
          if (k === "Enter") {
            if (this.selection?.kind === "fk" && this.selection.schema === this.eqBuilder.schema) {
              const sc = this.parsed.frames.find((s) => s.name === this.selection.schema);
              const fk = sc?.fks.find((f) => f.name === this.selection.name);
              if (fk) { e.preventDefault(); this.eqAppendArrow({ kind: "fk", name: fk.name, src: fk.src, dst: fk.dst }); return; }
            }
            e.preventDefault();
            this.eqCommit();
            return;
          }
        }
        if (k === "Tab") {
          e.preventDefault();
          this._cycleSelection(e.shiftKey ? -1 : 1);
          return;
        }
        if (k === "Enter" || k === "F2") {
          e.preventDefault();
          if (this.fkPendingSrc && this.selection?.entity && this.selection.schema === this.fkPendingSrc.schema) {
            const node = this.scene.entityNodes.get(`${this.selection.schema}.${this.selection.entity}`);
            const src = this.fkPendingSrc;
            this.fkPendingSrc = null;
            this.setTool("select");
            this.promptAddFk(src.schema, src.entity, this.selection.entity, node?.x || 400, node?.y || 260);
            return;
          }
          this.editSelectionPopover();
          return;
        }
        if (k === "Delete" || k === "Backspace") {
          e.preventDefault();
          this.deleteSelection();
          return;
        }
        if (["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"].includes(k) && this.selection?.kind === "entity") {
          e.preventDefault();
          const step = e.shiftKey ? 24 : 8;
          const key = `${this.selection.schema}.${this.selection.entity}`;
          const node = this.scene.entityNodes.get(key);
          if (!node) return;
          const dx = k === "ArrowLeft" ? -step : k === "ArrowRight" ? step : 0;
          const dy = k === "ArrowUp" ? -step : k === "ArrowDown" ? step : 0;
          this.layoutState.entities[key] = { x: node.x + dx, y: node.y + dy };
          this._saveLayout();
          this.scene = buildScene(this.parsed, this.layoutState);
          this.draw();
        }
      });

      c.addEventListener("keyup", (e) => {
        if (e.code === "Space") this.spaceHeld = false;
      });
    }

    _cycleSelection(dir) {
      const items = [];
      for (const sc of this.parsed.frames) {
        for (const ent of sc.entities) items.push({ kind: "entity", schema: sc.name, entity: ent });
        for (const fk of sc.fks) items.push({ kind: "fk", schema: sc.name, name: fk.name });
        for (const eq of sc.equations) items.push({ kind: "equation", schema: sc.name, name: eq.name });
      }
      if (!items.length) return;
      const curIdx = items.findIndex((it) =>
        it.kind === this.selection?.kind && it.schema === this.selection?.schema
        && it.entity === this.selection?.entity && it.name === this.selection?.name,
      );
      const next = items[(curIdx + dir + items.length) % items.length];
      this.selection = next;
      this.onSelectionChange(this.selection, this.parsed);
      this.draw();
    }

    // ------------------------------------------------------------------------- Rendering

    draw() {
      if (!this.active || !this.canvas) return;
      const m = this._metrics();
      const ctx = this.canvas.getContext("2d");
      if (this.canvas.width !== Math.round(m.w * m.dpr) || this.canvas.height !== Math.round(m.h * m.dpr)) {
        this.canvas.width = Math.round(m.w * m.dpr);
        this.canvas.height = Math.round(m.h * m.dpr);
      }
      const dark = document.documentElement.dataset.ideTheme === "dark" || document.documentElement.dataset.theme === "dark";
      const pal = {
        ink: dark ? "#e5e7eb" : "#111827",
        muted: dark ? "#94a3b8" : "#64748b",
        line: dark ? "#cbd5e1" : "#334155",
        accent: dark ? "#818cf8" : "#4f46e5",
        hot: "#d97706",
        ok: dark ? "#34d399" : "#059669",
        functor: dark ? "#c084fc" : "#7c3aed",
        frameFill: dark ? "rgba(30, 41, 59, 0.42)" : "rgba(248, 250, 252, 0.92)",
        frameBorder: dark ? "rgba(148, 163, 184, 0.35)" : "rgba(100, 116, 139, 0.32)",
        cardFill: dark ? "#0f172a" : "#ffffff",
        cardBorder: dark ? "#475569" : "#94a3b8",
        grid: dark ? "rgba(148,163,184,0.08)" : "rgba(100,116,139,0.09)",
      };

      ctx.setTransform(m.dpr, 0, 0, m.dpr, 0, 0);
      ctx.clearRect(0, 0, m.w, m.h);

      ctx.save();
      ctx.translate(m.w / 2 + this.panX, m.h / 2 + this.panY);
      ctx.scale(m.baseScale * this.zoom, m.baseScale * this.zoom);
      ctx.translate(-500, -300);

      // Subtle 2D grid background
      ctx.strokeStyle = pal.grid;
      ctx.lineWidth = 1;
      for (let gx = -400; gx <= 1400; gx += 40) {
        ctx.beginPath(); ctx.moveTo(gx, -200); ctx.lineTo(gx, 900); ctx.stroke();
      }
      for (let gy = -200; gy <= 900; gy += 40) {
        ctx.beginPath(); ctx.moveTo(-400, gy); ctx.lineTo(1400, gy); ctx.stroke();
      }

      if (!this.scene.schemas.length) {
        ctx.fillStyle = pal.muted;
        ctx.font = "600 16px system-ui, sans-serif";
        ctx.textAlign = "center";
        ctx.fillText("빈 캔버스를 더블클릭하거나 `S` 키를 눌러 첫 스키마 범주를 만드세요", 500, 290);
        ctx.restore();
        return;
      }

      // 1. Schema frames
      for (const { schema, frame } of this.scene.schemas) {
        const selected = this.selection?.kind === "schema" && this.selection.schema === schema.name;
        ctx.save();
        ctx.fillStyle = pal.frameFill;
        ctx.strokeStyle = selected ? pal.accent : pal.frameBorder;
        ctx.lineWidth = selected ? 2.2 : 1.3;
        ctx.beginPath();
        ctx.roundRect(frame.x, frame.y, frame.w, frame.h, 14);
        ctx.fill();
        ctx.stroke();

        // Header divider
        ctx.strokeStyle = pal.frameBorder;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(frame.x, frame.y + 34);
        ctx.lineTo(frame.x + frame.w, frame.y + 34);
        ctx.stroke();

        ctx.fillStyle = pal.ink;
        ctx.font = "700 15px system-ui, sans-serif";
        ctx.textAlign = "left";
        ctx.textBaseline = "middle";
        ctx.fillText(`${kindWords(schema).head} ${schema.name}`, frame.x + 14, frame.y + 18);

        for (const [btn, lbl] of [[frame.addEntityBtn, kindWords(schema).addNode], [frame.addEqBtn, kindWords(schema).addEq]]) {
          ctx.fillStyle = pal.cardFill;
          ctx.strokeStyle = pal.frameBorder;
          ctx.beginPath();
          ctx.roundRect(btn.x, btn.y, btn.w, btn.h, 6);
          ctx.fill();
          ctx.stroke();
          ctx.fillStyle = pal.ink;
          ctx.font = "600 11px system-ui, sans-serif";
          ctx.textAlign = "center";
          ctx.fillText(lbl, btn.x + btn.w / 2, btn.y + btn.h / 2 + 0.5);
        }
        ctx.restore();
      }

      // 2. Active equation arrow highlights
      const eqRefs = new Set();
      if (this.selection?.kind === "equation") {
        const sc = this.parsed.frames.find((s) => s.name === this.selection.schema);
        const eq = sc?.equations.find((e) => e.name === this.selection.name);
        if (eq) for (const step of [...eq.lhs, ...eq.rhs]) eqRefs.add(`${sc.name}.${step}`);
      }
      const composableSet = new Set();
      let activeComposeSchema = null;
      if (this.eqBuilder) {
        activeComposeSchema = this.eqBuilder.schema;
        const sc = this.parsed.frames.find((s) => s.name === this.eqBuilder.schema);
        if (sc) {
          if (!this.eqBuilder.startEntity) {
            for (const f of sc.fks) composableSet.add(f.name);
          } else {
            for (const c of composableArrows(sc, this.eqBuilder.curEntity, { allowAttr: true })) composableSet.add(c.name);
          }
        }
      } else if (this.mapPathBuilder) {
        activeComposeSchema = this.mapPathBuilder.targetSchema;
        const sc = this.parsed.frames.find((s) => s.name === this.mapPathBuilder.targetSchema);
        if (sc) {
          for (const c of composableArrows(sc, this.mapPathBuilder.curEntity, { allowAttr: this.mapPathBuilder.kind === "attr" })) {
            composableSet.add(c.name);
          }
        }
      }

      // 3. FK arrows
      for (const arr of this.scene.fkArrows) {
        const isSel = this.selection?.kind === "fk" && this.selection.schema === arr.schema && this.selection.name === arr.fk.name;
        const isEqHit = eqRefs.has(`${arr.schema}.${arr.fk.name}`);
        const isComp = activeComposeSchema === arr.schema && composableSet.has(arr.fk.name);
        const color = isSel ? pal.accent : isComp ? pal.hot : isEqHit ? pal.ok : pal.line;
        const lw = isSel || isComp || isEqHit ? 2.4 : 1.5;

        ctx.save();
        ctx.strokeStyle = color;
        ctx.lineWidth = lw;
        if (arr.loop) {
          const sA = arr.up ? 0.68 * Math.PI : -0.32 * Math.PI;
          const eA = arr.up ? 2.32 * Math.PI : 1.32 * Math.PI;
          ctx.beginPath();
          ctx.ellipse(arr.cx, arr.cy, arr.r * 0.9, arr.r, 0, sA, eA);
          ctx.stroke();
          const tx = arr.cx + arr.r * 0.9 * Math.cos(eA);
          const ty = arr.cy + arr.r * Math.sin(eA);
          for (const sgn of [-1, 1]) {
            const ha = (arr.up ? 1.55 : -1.55) + sgn * 0.45;
            ctx.beginPath();
            ctx.moveTo(tx, ty);
            ctx.lineTo(tx - 8 * Math.cos(ha), ty - 8 * Math.sin(ha));
            ctx.stroke();
          }
        } else {
          ctx.beginPath();
          ctx.moveTo(arr.s.x, arr.s.y);
          ctx.quadraticCurveTo(arr.cp.x, arr.cp.y, arr.e.x, arr.e.y);
          ctx.stroke();
          const ang = Math.atan2(arr.e.y - arr.cp.y, arr.e.x - arr.cp.x);
          for (const sgn of [-1, 1]) {
            const ha = ang + sgn * 0.42;
            ctx.beginPath();
            ctx.moveTo(arr.e.x, arr.e.y);
            ctx.lineTo(arr.e.x - 9 * Math.cos(ha), arr.e.y - 9 * Math.sin(ha));
            ctx.stroke();
          }
        }
        // Label pill
        ctx.fillStyle = pal.cardFill;
        ctx.strokeStyle = isSel || isComp ? color : "transparent";
        ctx.lineWidth = 1.2;
        ctx.beginPath();
        ctx.roundRect(arr.labelBox.x, arr.labelBox.y, arr.labelBox.w, arr.labelBox.h, 5);
        ctx.fill();
        if (isSel || isComp) ctx.stroke();
        ctx.fillStyle = isSel || isComp || isEqHit ? color : pal.ink;
        ctx.font = "600 12px var(--mono), monospace";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(arr.fk.name, arr.labelBox.x + arr.labelBox.w / 2, arr.labelBox.y + arr.labelBox.h / 2);
        ctx.restore();
      }

      // 4. Mapping functor arrows & badges
      for (const ma of this.scene.mappingArrows) {
        const isSel = this.selection?.kind === "mapping" && this.selection.mapping === ma.mapping.name;
        ctx.save();
        ctx.strokeStyle = isSel ? pal.accent : pal.functor;
        ctx.lineWidth = isSel ? 2.2 : 1.5;
        ctx.setLineDash([6, 4]);
        ctx.beginPath();
        ctx.moveTo(ma.s.x, ma.s.y);
        ctx.quadraticCurveTo(ma.cp.x, ma.cp.y, ma.e.x, ma.e.y);
        ctx.stroke();
        ctx.setLineDash([]);
        const ang = Math.atan2(ma.e.y - ma.cp.y, ma.e.x - ma.cp.x);
        for (const sgn of [-1, 1]) {
          ctx.beginPath();
          ctx.moveTo(ma.e.x, ma.e.y);
          ctx.lineTo(ma.e.x - 8 * Math.cos(ang + sgn * 0.45), ma.e.y - 8 * Math.sin(ang + sgn * 0.45));
          ctx.stroke();
        }
        ctx.restore();
      }
      for (const mb of this.scene.mappingBadges) {
        const isSel = this.selection?.kind === "mapping" && this.selection.mapping === mb.mapping.name;
        ctx.save();
        ctx.fillStyle = pal.cardFill;
        ctx.strokeStyle = isSel ? pal.accent : pal.functor;
        ctx.lineWidth = isSel ? 2 : 1.3;
        ctx.beginPath();
        ctx.roundRect(mb.box.x, mb.box.y, mb.box.w, mb.box.h, 999);
        ctx.fill();
        ctx.stroke();
        ctx.fillStyle = pal.functor;
        ctx.font = "700 11px system-ui, sans-serif";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(`${mb.mapping.name} : ${mb.mapping.source} → ${mb.mapping.target}`, mb.box.x + mb.box.w / 2, mb.box.y + mb.box.h / 2);
        ctx.restore();
      }

      // 5. Entity cards, attributes, and connection ports
      for (const node of this.scene.entityNodes.values()) {
        const isSel = this.selection?.kind === "entity" && this.selection.schema === node.schema && this.selection.entity === node.entity;
        const isHover = this.hover?.entity === node.entity && this.hover?.schema === node.schema;
        const x0 = node.x - node.w / 2;
        const y0 = node.y - node.h / 2;
        ctx.save();
        ctx.fillStyle = pal.cardFill;
        ctx.strokeStyle = isSel ? pal.accent : isHover ? pal.hot : pal.cardBorder;
        ctx.lineWidth = isSel ? 2.4 : 1.4;
        if (node.derived) ctx.setLineDash([4, 3]);
        ctx.beginPath();
        ctx.roundRect(x0, y0, node.w, node.h, node.kind === "schema" ? 10 : 16);
        ctx.fill();
        ctx.stroke();
        ctx.setLineDash([]);

        // Entity title bar
        ctx.fillStyle = node.derived ? pal.muted : pal.ink;
        ctx.font = `${node.derived ? "italic 600" : "700"} 13px system-ui, sans-serif`;
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(node.entity, node.x, node.kind === "schema" ? y0 + 16 : node.y + 0.5);

        if (node.kind === "schema") {
          ctx.strokeStyle = pal.frameBorder;
          ctx.lineWidth = 1;
          ctx.beginPath();
          ctx.moveTo(x0 + 6, y0 + 28);
          ctx.lineTo(x0 + node.w - 6, y0 + 28);
          ctx.stroke();
        }

        // Attribute rows
        for (const attr of node.attrs) {
          const aSel = this.selection?.kind === "attr" && this.selection.schema === node.schema && this.selection.name === attr.name;
          const aComp = activeComposeSchema === node.schema && composableSet.has(attr.name);
          if (aSel || aComp) {
            ctx.fillStyle = aSel ? "rgba(79,70,229,0.14)" : "rgba(217,119,6,0.16)";
            ctx.beginPath();
            ctx.roundRect(attr.box.x, attr.box.y, attr.box.w, attr.box.h, 4);
            ctx.fill();
          }
          ctx.fillStyle = aSel ? pal.accent : aComp ? pal.hot : pal.muted;
          ctx.font = "500 11px var(--mono), monospace";
          ctx.textAlign = "left";
          ctx.fillText(`${attr.name} : ${attr.type}`, attr.box.x + 4, attr.box.y + attr.box.h / 2);
        }

        // +속성 pill (database schemas only)
        if (node.addAttrBtn) {
          ctx.fillStyle = pal.muted;
          ctx.font = "600 10.5px system-ui, sans-serif";
          ctx.textAlign = "center";
          ctx.fillText("+ 속성", node.x, node.addAttrBtn.y + node.addAttrBtn.h / 2);
        }

        // Connection ports when hovered, selected, or in connect mode
        if (isSel || isHover || this.dragState?.mode === "connect" || this.tool === "fk") {
          for (const port of node.ports) {
            const hotPort = this.hover?.kind === "port" && this.hover.port === port;
            ctx.fillStyle = hotPort ? pal.hot : pal.accent;
            ctx.strokeStyle = pal.cardFill;
            ctx.lineWidth = 1.5;
            ctx.beginPath();
            ctx.arc(port.x, port.y, hotPort ? 5.5 : 4.2, 0, Math.PI * 2);
            ctx.fill();
            ctx.stroke();
          }
        }
        ctx.restore();
      }

      // 6. Equation pills at frame bottom
      for (const eb of this.scene.eqBadges) {
        const isSel = this.selection?.kind === "equation" && this.selection.schema === eb.schema && this.selection.name === eb.eq.name;
        ctx.save();
        ctx.fillStyle = pal.cardFill;
        ctx.strokeStyle = isSel ? pal.accent : pal.ok;
        ctx.lineWidth = isSel ? 2 : 1.1;
        ctx.beginPath();
        ctx.roundRect(eb.box.x, eb.box.y, eb.box.w, eb.box.h, 999);
        ctx.fill();
        ctx.stroke();
        ctx.fillStyle = isSel ? pal.accent : pal.ok;
        ctx.font = "600 10.5px var(--mono), monospace";
        ctx.textAlign = "left";
        ctx.textBaseline = "middle";
        const maxChars = Math.floor((eb.box.w - 14) / 6.4);
        const label = eb.text.length > maxChars ? eb.text.slice(0, Math.max(4, maxChars - 1)) + "…" : eb.text;
        ctx.fillText(label, eb.box.x + 8, eb.box.y + eb.box.h / 2);
        ctx.restore();
      }

      // 7. Live drag wire when connecting FK / Mapping
      if (this.dragState?.mode === "connect") {
        const srcNode = this.scene.entityNodes.get(`${this.dragState.srcSchema}.${this.dragState.srcEntity}`);
        if (srcNode) {
          const s = boxExitPoint(srcNode, this.dragState.x, this.dragState.y, 2);
          ctx.save();
          ctx.strokeStyle = pal.hot;
          ctx.lineWidth = 2;
          ctx.setLineDash([5, 4]);
          ctx.beginPath();
          ctx.moveTo(s.x, s.y);
          ctx.lineTo(this.dragState.x, this.dragState.y);
          ctx.stroke();
          ctx.restore();
        }
      }

      ctx.restore();
    }
  }

  const api = {
    TYPES,
    parseSource,
    schemaToLines,
    mappingToLines,
    schemaFromJson,
    parsePathTokens,
    buildPathExpr,
    pathEndpoints,
    validateEquation,
    validateMappingPath,
    composableArrows,
    mutate,
    buildScene,
    hitTestScene,
    CanvasEditor,
  };

  if (typeof module !== "undefined" && module.exports) module.exports = api;
  if (root) root.QNBCatEdit = api;
})(typeof window !== "undefined" ? window : globalThis);
