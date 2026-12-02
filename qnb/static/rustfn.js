"use strict";

/* Rust function-level debugging helpers: find the functions of a source file that can be called on
 * their own (free functions and impl methods, not trait declarations or nested functions), and build
 * argument expressions for their parameters — typed in by the user or generated at random from the
 * parameter type. */
window.QNBRustFn = (() => {
  /* Comments, string and char literals become spaces (newlines kept) so braces and parentheses inside
   * them don't count and line numbers stay the same. */
  function blank(src) {
    let out = "";
    let i = 0;
    const n = src.length;
    const pad = (text) => text.replace(/[^\n]/g, " ");
    while (i < n) {
      const c = src[i];
      const next = src[i + 1];
      if (c === "/" && next === "/") {
        const end = src.indexOf("\n", i);
        const stop = end < 0 ? n : end;
        out += pad(src.slice(i, stop));
        i = stop;
      } else if (c === "/" && next === "*") {
        let depth = 1;
        let j = i + 2;
        while (j < n && depth) {
          if (src[j] === "/" && src[j + 1] === "*") { depth++; j += 2; }
          else if (src[j] === "*" && src[j + 1] === "/") { depth--; j += 2; }
          else j++;
        }
        out += pad(src.slice(i, j));
        i = j;
      } else if (c === "r" && /^r#*"/.test(src.slice(i, i + 8)) && !/\w/.test(src[i - 1] || "")) {
        const hashes = src.slice(i + 1).match(/^#*/)[0];
        const close = "\"" + hashes;
        const end = src.indexOf(close, i + 2 + hashes.length);
        const stop = end < 0 ? n : end + close.length;
        out += pad(src.slice(i, stop));
        i = stop;
      } else if (c === "\"") {
        let j = i + 1;
        while (j < n && src[j] !== "\"") j += src[j] === "\\" ? 2 : 1;
        out += pad(src.slice(i, j + 1));
        i = j + 1;
      } else if (c === "'" && /^'(?:\\.[^']*|[^\\'\n])'/.test(src.slice(i, i + 12))) {
        const m = src.slice(i).match(/^'(?:\\.[^']*|[^\\'\n])'/)[0];
        out += pad(m);
        i += m.length;
      } else {
        out += c;
        i++;
      }
    }
    return out;
  }

  /* Index just past the bracket that closes the one at `open` (any of (<[{ with its own pair). */
  function matching(text, open) {
    const pairs = { "(": ")", "<": ">", "[": "]", "{": "}" };
    const opener = text[open];
    const closer = pairs[opener];
    let depth = 0;
    for (let i = open; i < text.length; i++) {
      const c = text[i];
      if (opener === "<" && c === ">" && text[i - 1] === "-") continue; // `->` inside Fn(..) -> T
      if (c === opener) depth++;
      else if (c === closer && --depth === 0) return i + 1;
    }
    return text.length;
  }

  /* Split at commas that are not nested inside brackets. */
  function splitTop(text) {
    const parts = [];
    let depth = 0;
    let start = 0;
    for (let i = 0; i < text.length; i++) {
      const c = text[i];
      if ("(<[{".includes(c)) depth++;
      else if (c === ">" && text[i - 1] === "-") continue;
      else if (")>]}".includes(c)) depth--;
      else if (c === "," && depth === 0) {
        parts.push(text.slice(start, i));
        start = i + 1;
      }
    }
    parts.push(text.slice(start));
    return parts.map((p) => p.trim()).filter(Boolean);
  }

  const squash = (text) => text.replace(/\s+/g, " ").trim();

  function parseParams(text, implType) {
    let selfKind = null;
    const params = [];
    for (const raw of splitTop(text)) {
      const part = squash(raw);
      const self = part.match(/^(&\s*(?:'\w+\s+)?(mut\s+)?)?(mut\s+)?self\b(?:\s*:\s*(.+))?$/);
      if (self) {
        selfKind = self[1] ? (self[2] ? "&mut self" : "&self") : "self";
        continue;
      }
      const colon = topColon(part);
      if (colon < 0) continue;
      const pattern = part.slice(0, colon).trim().replace(/^mut\s+/, "").replace(/^ref\s+/, "");
      let type = part.slice(colon + 1).trim();
      if (implType) type = type.replace(/\bSelf\b/g, implType);
      params.push({ name: pattern, type });
    }
    return { selfKind, params };
  }

  /* The `:` between a parameter pattern and its type (not the `::` of a path). */
  function topColon(text) {
    let depth = 0;
    for (let i = 0; i < text.length; i++) {
      const c = text[i];
      if ("(<[{".includes(c)) depth++;
      else if (")>]}".includes(c)) depth--;
      else if (c === ":" && depth === 0 && text[i + 1] !== ":" && text[i - 1] !== ":") return i;
    }
    return -1;
  }

  const typeParamNames = (generics) => splitTop(generics)
    .map((g) => g.replace(/^const\s+/, "").split(/[:=\s]/)[0])
    .filter((g) => /^[A-Za-z_]\w*$/.test(g));

  /* `impl<T> Trait for Type<T>` / `impl Type` → { type: "Type", generics: ["T"] } (generic arguments
   * of the type are left to inference). */
  function implTarget(header) {
    let body = squash(header.replace(/^impl\s*/, ""));
    let generics = [];
    if (body.startsWith("<")) {
      const end = matching(body, 0);
      generics = typeParamNames(body.slice(1, end - 1));
      body = body.slice(end).trim();
    }
    const forIdx = body.search(/\bfor\b/);
    if (forIdx >= 0) body = body.slice(forIdx + 3).trim();
    body = body.replace(/\bwhere\b[\s\S]*$/, "").trim();
    const name = body.match(/^[A-Za-z_][\w:]*/);
    return { type: name ? name[0] : "?", generics };
  }

  function lineAt(text, index) {
    let line = 1;
    for (let i = 0; i < index; i++) if (text.charCodeAt(i) === 10) line++;
    return line;
  }

  /* Functions that can be debugged on their own: top-level `fn`s and methods of `impl` blocks. */
  function parse(src) {
    const text = blank(String(src || ""));
    const fns = [];
    const ctx = []; // { kind: "impl" (with type, generics) | "trait" | "mod" | "fn" | "block" }
    let i = 0;
    let header = "";
    while (i < text.length) {
      const c = text[i];
      if (c === "{") {
        const h = squash(header);
        let entry = { kind: "block" };
        if (/(?:^|\s)impl\b/.test(h)) entry = { kind: "impl", ...implTarget(h.slice(h.search(/\bimpl\b/))) };
        else if (/(?:^|\s)trait\s+\w+/.test(h)) entry = { kind: "trait" };
        else if (/(?:^|\s)mod\s+\w+$/.test(h)) entry = { kind: "mod" };
        ctx.push(entry);
        header = "";
        i++;
        continue;
      }
      if (c === "}") {
        ctx.pop();
        header = "";
        i++;
        continue;
      }
      if (c === ";") {
        header = "";
        i++;
        continue;
      }
      const inside = ctx.length ? ctx[ctx.length - 1] : null;
      const fnHere = /\bfn\s+([A-Za-z_]\w*)/y;
      fnHere.lastIndex = i;
      const m = (i === 0 || !/\w/.test(text[i - 1])) && text.startsWith("fn", i) ? fnHere.exec(text) : null;
      if (m) {
        let j = i + m[0].length;
        while (/\s/.test(text[j] || "")) j++;
        let generics = "";
        if (text[j] === "<") {
          const end = matching(text, j);
          generics = text.slice(j + 1, end - 1);
          j = end;
          while (/\s/.test(text[j] || "")) j++;
        }
        if (text[j] !== "(") { i = j; continue; }
        const close = matching(text, j);
        const paramText = text.slice(j + 1, close - 1);
        let k = close;
        while (k < text.length && text[k] !== "{" && text[k] !== ";") {
          if (text[k] === "<" || text[k] === "(" || text[k] === "[") { k = matching(text, k); continue; }
          k++;
        }
        const tail = squash(text.slice(close, k));
        const ret = (tail.match(/^->\s*(.*?)(?:\s+where\b.*)?$/) || [])[1] || "";
        const hasBody = text[k] === "{";
        // callable from the harness: top-level functions and impl methods (not inside a mod, trait or fn)
        const implType = inside?.kind === "impl" ? inside.type : null;
        if (hasBody && (!inside || implType)) {
          const { selfKind, params } = parseParams(paramText, implType);
          const typeParams = [...(implType ? inside.generics : []), ...typeParamNames(generics)];
          fns.push({
            name: m[1], line: lineAt(text, i), implType, selfKind, params, ret,
            generics: typeParams, isMain: m[1] === "main" && !implType,
          });
        }
        header = "";
        i = k;
        if (hasBody) {
          ctx.push({ kind: "fn" });
          i = k + 1;
        }
        continue;
      }
      header += c;
      i++;
    }
    return fns;
  }

  /* ---------- values ---------- */

  function rng(seed) {
    if (seed === undefined || seed === null) return Math.random;
    let s = (Number(seed) >>> 0) || 1;
    return () => {
      s ^= s << 13; s >>>= 0;
      s ^= s >>> 17;
      s ^= s << 5; s >>>= 0;
      return s / 4294967296;
    };
  }

  const WORDS = ["apple", "kiwi", "rust", "graph", "node", "tree", "lamp", "zebra", "moon", "seed", "cat", "data"];
  const INT = /^(?:i8|i16|i32|i64|i128|isize)$/;
  const UINT = /^(?:u8|u16|u32|u64|u128|usize)$/;

  /* The type's head and generic arguments: "HashMap<String, Vec<i32>>" → ["HashMap", ["String", "Vec<i32>"]]. */
  function head(type) {
    const lt = type.indexOf("<");
    if (lt < 0) return [type.trim(), []];
    const end = matching(type, lt);
    return [type.slice(0, lt).trim(), splitTop(type.slice(lt + 1, end - 1))];
  }

  function lastSegment(path) {
    const parts = path.split("::");
    return parts[parts.length - 1];
  }

  /* A random Rust expression of `type`. `ctx` gives the file's functions (to use Type::new(..) for
   * user types), the function's generic parameter names and a random source. */
  function randomValue(type, ctx = {}, depth = 0) {
    const r = ctx.random || Math.random;
    const pick = (list) => list[Math.floor(r() * list.length)];
    const int = (lo, hi) => lo + Math.floor(r() * (hi - lo + 1));
    const len = () => int(depth ? 2 : 3, depth ? 3 : 6);
    const many = (t) => Array.from({ length: len() }, () => randomValue(t, ctx, depth + 1));
    let t = squash(String(type || "")).replace(/'\w+\s*/g, "").replace(/\bdyn\s+/g, "");
    if (!t || depth > 4) return "Default::default()";
    if (t.startsWith("&")) {
      const mut = /^&\s*mut\b/.test(t);
      const inner = t.replace(/^&\s*(?:mut\s+)?/, "");
      if (inner === "str") return JSON.stringify(pick(WORDS));
      if (/^\[.*\]$/.test(inner) && !/;/.test(inner)) {
        const items = many(inner.slice(1, -1));
        return (mut ? "&mut " : "&") + "[" + items.join(", ") + "]";
      }
      return (mut ? "&mut " : "&") + randomValue(inner, ctx, depth);
    }
    if ((ctx.generics || []).includes(t)) return String(int(-5, 20));
    if (INT.test(t)) return String(t === "i8" ? int(-20, 20) : int(-10, 30));
    if (UINT.test(t)) return String(int(0, 20));
    if (t === "f32" || t === "f64") return (int(-100, 300) / 10).toFixed(1);
    if (t === "bool") return r() < 0.5 ? "true" : "false";
    if (t === "char") return "'" + String.fromCharCode(97 + int(0, 25)) + "'";
    if (t === "String") return `String::from(${JSON.stringify(pick(WORDS))})`;
    if (t === "()") return "()";
    if (t.startsWith("(") && t.endsWith(")")) {
      return "(" + splitTop(t.slice(1, -1)).map((x) => randomValue(x, ctx, depth + 1)).join(", ") + (splitTop(t.slice(1, -1)).length === 1 ? ",)" : ")");
    }
    if (t.startsWith("[") && t.endsWith("]")) {
      const arr = t.slice(1, -1).match(/^(.*);\s*(\d+)\s*$/);
      if (arr) return "[" + Array.from({ length: Math.min(Number(arr[2]), 16) }, () => randomValue(arr[1], ctx, depth + 1)).join(", ") + "]";
      return "[" + many(t.slice(1, -1)).join(", ") + "]";
    }
    if (/^impl\s/.test(t)) return "Default::default()";
    const [base, args] = head(t);
    const name = lastSegment(base);
    const a0 = args[0] || "i32";
    switch (name) {
      case "Vec": return "vec![" + many(a0).join(", ") + "]";
      case "VecDeque": return "std::collections::VecDeque::from(vec![" + many(a0).join(", ") + "])";
      case "LinkedList": return "std::collections::LinkedList::from([" + many(a0).join(", ") + "])";
      case "BinaryHeap": return "std::collections::BinaryHeap::from(vec![" + many(a0).join(", ") + "])";
      case "HashSet": case "BTreeSet":
        return `std::collections::${name}::from([` + many(a0).join(", ") + "])";
      case "HashMap": case "BTreeMap": {
        const pairs = Array.from({ length: len() }, () => `(${randomValue(a0, ctx, depth + 1)}, ${randomValue(args[1] || "i32", ctx, depth + 1)})`);
        return `std::collections::${name}::from([` + pairs.join(", ") + "])";
      }
      case "Option": return r() < 0.8 ? `Some(${randomValue(a0, ctx, depth + 1)})` : "None";
      case "Result": return `Ok(${randomValue(a0, ctx, depth + 1)})`;
      case "Box": return `Box::new(${randomValue(a0, ctx, depth + 1)})`;
      case "Rc": return `std::rc::Rc::new(${randomValue(a0, ctx, depth + 1)})`;
      case "Arc": return `std::sync::Arc::new(${randomValue(a0, ctx, depth + 1)})`;
      case "RefCell": return `std::cell::RefCell::new(${randomValue(a0, ctx, depth + 1)})`;
      case "Cell": return `std::cell::Cell::new(${randomValue(a0, ctx, depth + 1)})`;
      default: break;
    }
    return constructorFor(t, ctx, depth) || "Default::default()";
  }

  /* A user type built with its own associated constructor (`Type::new(..)`, or any associated fn without
   * self that returns Self / the type), with random arguments. */
  function constructorFor(type, ctx = {}, depth = 0) {
    const name = lastSegment(head(type)[0]);
    const fns = (ctx.functions || []).filter((f) => f.implType && lastSegment(f.implType) === name && !f.selfKind
      && (/^(?:Self|\w+)$/.test(f.ret) && (f.ret === "Self" || f.ret === name)));
    if (!fns.length) return null;
    const ctor = fns.find((f) => f.name === "new") || fns.find((f) => !f.params.length) || fns[0];
    const args = ctor.params.map((p) => randomValue(p.type, { ...ctx, generics: ctor.generics }, depth + 1));
    return `${ctor.implType}::${ctor.name}(${args.join(", ")})`;
  }

  /* Starting values: random for every parameter (a constructor or Default for self). */
  function defaults(fn, functions, random) {
    const ctx = { functions, generics: fn.generics, random };
    return {
      self: fn.selfKind ? (constructorFor(fn.implType, ctx) || "Default::default()") : null,
      args: fn.params.map((p) => randomValue(p.type, ctx)),
    };
  }

  function signature(fn) {
    const params = [fn.selfKind, ...fn.params.map((p) => `${p.name}: ${p.type}`)].filter(Boolean).join(", ");
    return `${fn.implType ? fn.implType + "::" : ""}${fn.name}(${params})${fn.ret ? " -> " + fn.ret : ""}`;
  }

  /* Same function across edits: name + impl type + parameter list. */
  function key(fn) {
    return [fn.implType || "", fn.name, fn.selfKind || "", ...fn.params.map((p) => p.name + ":" + p.type)].join("|");
  }

  return { parse, randomValue, constructorFor, defaults, signature, key, rng, blank };
})();

if (typeof module !== "undefined") module.exports = window.QNBRustFn;
