"""Side-effect analysis per function.

Works on the IR the branch-analysis front ends produce (``branchcheck``) and decides, for every
function of a file, whether calling it can be observed from outside besides its return value:

* ``param``   – it changes something the caller passed by reference (list/array/object contents,
  C++ ``T&``, Rust ``&mut``, a pointer target);
* ``field``   – it changes object state (``self.x``, ``this.x``);
* ``global``  – it writes a variable that is neither a parameter nor a local (globals, statics,
  Java fields used without ``this``, JavaScript outer variables);
* ``io``      – input/output (print, files, console, streams);
* ``nondet``  – randomness or the clock;
* ``call``    – a call to code outside the file whose effects are unknown;
* ``exception`` – it can raise / throw / panic / exit (listed, but does not make a function impure).

Calls to functions of the same file inherit the callee's effects (marked with ``via``), and a
callee that mutates its own parameter is mapped back onto the caller's argument.
"""

import re

from .branchcheck import E

IO_CALLS = {
    "print", "input", "open", "printf", "puts", "putchar", "scanf", "fprintf", "fputs", "fwrite", "fread", "fopen",
    "fclose", "getchar", "gets", "fgets", "perror", "write", "read", "readline", "readlines", "writelines",
    "alert", "prompt", "fetch", "require",
}
IO_PREFIXES = ("System.out.", "System.err.", "System.in.", "console.", "std::cout", "std::cerr", "std::cin",
               "std::fs::", "fs::", "std::io::", "io::", "os.", "sys.stdout.", "sys.stderr.", "sys.stdin.",
               "shutil.", "subprocess.", "pathlib.", "Files.", "document.", "window.", "localStorage.",
               "logging.", "logger.", "log.")
IO_STREAMS = {"cout", "cerr", "cin", "clog", "std::cout", "std::cerr", "std::cin", "std::clog", "System.out",
              "System.err", "System.in"}
NONDET = re.compile(r"(?:^|[.:])(?:random|randint|randrange|choice|shuffle|uniform|rand|srand|rand_r|"
                    r"thread_rng|time|clock|now|currentTimeMillis|nanoTime|perf_counter|monotonic|uuid4|"
                    r"getrandom|random_device)$|^(?:random|secrets|Math\.random|Date\.now|std::chrono)")
PURE_CALLS = {
    "len", "abs", "min", "max", "sum", "sorted", "reversed", "range", "enumerate", "zip", "map", "filter", "any",
    "all", "int", "float", "str", "bool", "list", "tuple", "dict", "set", "frozenset", "round", "divmod", "pow",
    "ord", "chr", "hash", "id", "isinstance", "type", "repr", "format", "iter", "next", "hex", "bin", "oct",
    "sqrt", "floor", "ceil", "fabs", "exp", "log", "log2", "log10", "sin", "cos", "tan", "atan2", "hypot",
    "gcd", "lcm", "strlen", "strcmp", "memcmp", "toupper", "tolower", "isdigit", "isalpha", "isspace",
    "parseInt", "parseFloat", "Number", "String", "Boolean", "Some", "Ok", "Err", "Box::new", "Vec::new",
    "Vec::with_capacity", "String::new", "String::from", "HashMap::new", "HashSet::new", "vec", "format",
    "std::max", "std::min", "std::abs", "std::swap", "std::move", "std::make_pair", "make_pair",
    "Integer.parseInt", "Integer.valueOf", "String.valueOf", "Arrays.asList", "List.of", "Objects.equals",
    "Character.isDigit", "Character.isLetter",
}
PURE_METHODS = {
    "len", "size", "length", "is_empty", "isEmpty", "empty", "get", "contains", "contains_key", "containsKey",
    "starts_with", "ends_with", "startsWith", "endsWith", "find", "index", "count", "keys", "values", "items",
    "iter", "into_iter", "map", "filter", "collect", "clone", "to_string", "toString", "to_owned", "copied",
    "cloned", "unwrap", "unwrap_or", "expect", "as_str", "as_ref", "abs", "min", "max", "pow", "sqrt", "trim",
    "split", "join", "upper", "lower", "strip", "format", "charAt", "substring", "substr", "slice", "at",
    "indexOf", "equals", "compareTo", "hashCode", "first", "last", "chars", "bytes", "sum", "product",
    "rev", "enumerate", "zip", "len_utf8", "to_vec", "front", "back", "begin", "end", "data", "c_str", "str",
    "copy", "decode", "encode", "isdigit", "isalpha", "replace", "toFixed", "includes", "some", "every",
    "reduce", "concat", "entries", "has", "peek", "partial_cmp", "cmp", "eq",
}
MUTATORS = {"push", "pop", "clear", "grow", "shrink", "shuffle"}
EFFECT_LABELS = {
    "param": "매개변수 변경", "field": "객체 상태 변경", "global": "전역 변수 쓰기", "io": "입출력",
    "nondet": "비결정적 값", "call": "알 수 없는 외부 호출", "exception": "예외 · 종료 가능",
}


def short(name):
    return re.split(r"::|\.", name)[-1] if name else name


def by_reference(param, language):
    """Whether changes to this parameter (or its contents) are visible to the caller."""
    ty = (param.get("type") or "").replace(" ", "")
    sort = param.get("sort")
    if language == "rust":
        return ty.startswith("&mut")
    if language == "cpp":
        if "const" in (param.get("type") or "").split() and "&" in ty and "*" not in ty:
            return False
        return "&" in ty or "*" in ty or ty.endswith("[]")
    # Python, Java, JavaScript: objects, lists and arrays are shared with the caller; numbers are copies
    return sort not in ("int", "real", "bool")


class Collector:
    def __init__(self, fn, language):
        self.fn = fn
        self.lang = language
        self.params = {p["name"]: p for p in fn["params"]}
        self.writes = []      # (name, line, how) how: rebind | mutate | deref
        self.calls = []       # (name, owner, args, line)
        self.methods = []     # (receiver, kind, line)
        self.effects = []
        self.declared = set()
        self.assigned = set()
        self.globals = set()
        self.walk(fn["body"])

    def add(self, kind, line, target, detail=""):
        self.effects.append({"kind": kind, "line": line, "target": target, "detail": detail, "via": []})

    def walk(self, block):
        for s in block:
            k = s["k"]
            line = s.get("line", 0)
            if k == "assign":
                if s.get("decl"):
                    self.declared.add(s["name"])
                else:
                    self.writes.append((s["name"], line, "rebind"))
                self.assigned.add(s["name"])
                self.expr(s["expr"])
            elif k == "havoc":
                for n in s["names"]:
                    if s.get("decl"):
                        self.declared.add(n)
                    else:
                        self.writes.append((n, line, "rebind"))
                    self.assigned.add(n)
            elif k == "global":
                self.globals.update(s["names"])
            elif k in ("expr", "return", "assert"):
                if s.get("expr") is not None:
                    self.expr(s["expr"])
                if k == "assert":
                    self.add("exception", line, "assert", "assert가 실패하면 예외")
            elif k == "raise":
                self.add("exception", line, "raise", "")
            elif k == "effect":
                self.add(s["kind"], line, s.get("detail", ""), s.get("detail", ""))
            elif k == "if":
                self.expr(s["cond"])
                self.walk(s["then"])
                self.walk(s["else"])
            elif k == "loop":
                for part in ("init", "pre", "body", "step", "orelse"):
                    self.walk(s[part])
                self.expr(s["cond"])
            elif k == "block":
                self.walk(s["body"])
            elif k == "try":
                self.walk(s["body"])
                for h in s["handlers"]:
                    self.walk(h)

    def expr(self, e):
        if not isinstance(e, E):
            return
        op, a = e.op, e.args
        if op == "assign":
            self.writes.append((a[0], e.line, "deref" if len(a) > 2 and a[2] == "deref" else "rebind"))
            self.assigned.add(a[0])
        elif op == "inc":
            self.writes.append((a[0], e.line, "rebind"))
            self.assigned.add(a[0])
        elif op == "store":
            self.writes.append((a[0], e.line, "mutate"))
        elif op == "method" and isinstance(a[0], str):
            self.methods.append((a[0], a[1], e.line))
        elif op == "call":
            self.calls.append((a[0], a[1], a[2], e.line))
        elif op == "abort":
            self.add("exception", e.line, "exit", "프로그램 종료")
        elif op == "assertexpr":
            self.add("exception", e.line, "assert", "assert가 실패하면 종료")
        elif op in ("var", "bitop") and op == "var" and a[0] in IO_STREAMS:
            self.add("io", e.line, a[0], a[0])
        for x in a:
            if isinstance(x, E):
                self.expr(x)
            elif isinstance(x, (list, tuple)):
                for y in x:
                    self.expr(y)

    # ---- classification ----
    def is_local(self, name):
        if name.startswith("§"):
            return True
        if self.lang == "python":
            return name not in self.globals and name not in self.params and "." not in name \
                and name in self.assigned
        return name in self.declared

    def classify_target(self, name, line, how, detail):
        base = name.split(".")[0]
        if "." in name:
            if base in ("self", "this", "cls"):
                self.add("field", line, name, detail)
            elif base in self.params:
                if by_reference(self.params[base], self.lang) or self.lang in ("python", "java", "javascript"):
                    self.add("param", line, name, detail)
            elif not self.is_local(base):
                self.add("global", line, name, detail)
            return
        if name in self.params:
            p = self.params[name]
            if how == "mutate" and by_reference(p, self.lang):
                self.add("param", line, name, detail)
            elif how == "deref":
                self.add("param", line, name, detail or "역참조 쓰기")
            elif how == "rebind" and self.lang == "cpp" and "&" in (p.get("type") or "") \
                    and "const" not in (p.get("type") or "").split():
                self.add("param", line, name, detail or "참조 매개변수에 대입")
            return
        if self.is_local(name):
            return
        if self.lang == "python" and name not in self.globals and how == "rebind":
            return  # plain Python assignment creates a local
        # an undeclared name in a Java method is a field of `this`
        self.add("field" if self.lang == "java" else "global", line, name, detail)

    def classify(self, local_functions):
        for name, line, how in self.writes:
            self.classify_target(name, line, how, "")
        for recv, kind, line in self.methods:
            if kind in MUTATORS:
                self.classify_target(recv, line, "mutate", f".{kind}")
        resolved = []
        for name, owner, args, line in self.calls:
            s = short(name)
            if name in local_functions or s in local_functions and (owner is None or owner in ("self", "this")
                                                                   or name.startswith(("self.", "this."))):
                resolved.append((local_functions.get(name) or local_functions[s], args, line))
                continue
            if name in IO_CALLS or s in IO_CALLS and owner is None or name.startswith(IO_PREFIXES) \
                    or name.split(".")[0] in IO_STREAMS:
                self.add("io", line, name, f"{name}(…)")
                continue
            if NONDET.search(name):
                self.add("nondet", line, name, f"{name}(…)")
                continue
            if name in PURE_CALLS or (owner is None and s in PURE_CALLS) or name.startswith(("math.", "Math.", "std::cmp::")):
                continue
            if owner is not None:
                if s in PURE_METHODS:
                    continue
                base = owner.split(".")[0]
                if base in ("self", "this"):
                    self.add("field", line, owner, f".{s}(…) 호출")
                elif owner in self.params or base in self.params:
                    p = self.params.get(owner) or self.params.get(base)
                    if by_reference(p, self.lang) or self.lang in ("python", "java", "javascript"):
                        self.add("param", line, owner, f".{s}(…) 호출")
                elif self.is_local(owner) or self.is_local(base):
                    continue
                else:
                    self.add("call", line, name, f"{name}(…)")
                continue
            if name == "…" or s[:1].isupper() and self.lang in ("java", "cpp", "rust", "javascript"):
                continue  # constructors of values
            self.add("call", line, name, f"{name}(…)")
        return resolved


def analyze_effects(functions, language):
    """Effects of every function (dicts from a branchcheck front end), keyed by position in the list."""
    names = {}
    for i, fn in enumerate(functions):
        if fn.get("module"):
            continue
        names.setdefault(fn["name"], i)
        names.setdefault(short(fn["name"]), i)
    collectors = [Collector(fn, language) for fn in functions]
    calls = [c.classify(names) for c in collectors]
    effects = [list(c.effects) for c in collectors]
    # propagate callee effects to callers until nothing changes
    for _ in range(len(functions) + 1):
        changed = False
        for i, (collector, resolved) in enumerate(zip(collectors, calls)):
            have = {(e["kind"], e["target"], tuple(e["via"])) for e in effects[i]}
            for callee, args, line in resolved:
                if callee == i:
                    continue
                callee_fn = functions[callee]
                params = [p["name"] for p in callee_fn["params"]]
                for eff in effects[callee]:
                    via = [callee_fn["name"]] + eff["via"]
                    if len(via) > 6:
                        continue
                    if eff["kind"] == "param":
                        base = eff["target"].split(".")[0]
                        if base not in params:
                            continue
                        k = params.index(base)
                        arg = args[k] if k < len(args) else None
                        while isinstance(arg, E) and arg.op == "addr":
                            arg = arg.args[0]
                        if not (isinstance(arg, E) and arg.op == "var"):
                            continue
                        target = arg.args[0]
                        before = len(collector.effects)
                        collector.classify_target(target, line, "mutate", f"{callee_fn['name']}(…) 안에서")
                        new = collector.effects[before:]
                        del collector.effects[before:]
                        for n in new:
                            n["via"] = via
                            key = (n["kind"], n["target"], tuple(n["via"]))
                            if key not in have:
                                have.add(key)
                                effects[i].append(n)
                                changed = True
                        continue
                    item = dict(eff, line=line, via=via)
                    key = (item["kind"], item["target"], tuple(via))
                    if key not in have:
                        have.add(key)
                        effects[i].append(item)
                        changed = True
        if not changed:
            break
    out = []
    for fn, effs in zip(functions, effects):
        seen = set()
        unique = []
        for e in sorted(effs, key=lambda e: (len(e["via"]), e["line"])):
            key = (e["kind"], e["target"], e["via"][0] if e["via"] else "")
            if key in seen:
                continue
            seen.add(key)
            unique.append(dict(e, label=EFFECT_LABELS[e["kind"]]))
        unique.sort(key=lambda e: (e["line"], e["kind"]))
        kinds = sorted({e["kind"] for e in unique})
        out.append({
            "pure": not any(k != "exception" for k in kinds),
            "kinds": kinds,
            "effects": unique[:60],
        })
    return out
