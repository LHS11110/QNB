"""Branch and loop analysis with the Z3 SMT solver.

Every function in a source file is executed symbolically: parameters become Z3
constants, assignments build terms, and at each ``if`` / ``while`` / ``for`` the
solver decides whether the condition can be true and whether it can be false
under the path that reaches it. The answer comes with a concrete witness input
for each side. Loops are unrolled a few times; after that the variables they
change are abstracted (with Houdini-inferred invariants) so the analysis stays
finite, and a linear ranking function is searched to prove termination. A state
that repeats after one iteration is reported as an infinite loop.

The model is deliberately simple: unbounded integers (no overflow), no pointer
aliasing, unknown calls return arbitrary values. Within that model the verdicts
"always", "never" and "unreachable" are sound: every reachable state is
over-approximated, so a side the solver rules out cannot happen. "both" can be
spurious once values were abstracted (``approx`` is then set on the function).

Nothing here executes user code: Python is read with ``ast`` and C, C++, Java,
JavaScript and Rust with a small tokenizer and recursive-descent parser.
"""

import ast
import re
import time
from fractions import Fraction

try:
    import z3
except ImportError:  # pragma: no cover - reported to the caller
    z3 = None

MAX_SOURCE = 64 * 1024
MAX_FUNCTIONS = 40
TIME_BUDGET = 8.0           # seconds for one file
CHECK_TIMEOUT_MS = 1500     # one solver query
MAX_STEPS = 40000           # statements executed symbolically per file
UNROLL = (8, 4, 2)          # loop unrolling by nesting depth
MAX_WITNESS_ELEMENTS = 8
HOUDINI_CANDIDATES = 48
LOOP_UNROLL_SECONDS = 0.8     # an expensive loop switches to its abstract state early
MAX_CONCRETE_ITERATIONS = 256  # iterations whose condition is a constant do not count against UNROLL

LANGUAGE_NAMES = {
    "python": "Python", "cpp": "C/C++", "java": "Java", "javascript": "JavaScript", "rust": "Rust",
}
EXTENSIONS = {
    ".py": "python", ".c": "cpp", ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp", ".h": "cpp", ".hpp": "cpp",
    ".java": "java", ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript", ".ts": "javascript",
    ".rs": "rust",
}


class AnalysisError(Exception):
    pass


class Budget(Exception):
    pass


# --------------------------------------------------------------------------------------------
# IR
# --------------------------------------------------------------------------------------------

class E:
    """Expression node: op plus arguments. ``line`` locates warnings."""
    __slots__ = ("op", "args", "line")

    def __init__(self, op, *args, line=0):
        self.op = op
        self.args = args
        self.line = line

    def __repr__(self):  # pragma: no cover - debugging aid
        return f"E({self.op}, {', '.join(map(repr, self.args))})"


COMPARISONS = ("==", "!=", "<", "<=", ">", ">=")
NEGATE = {"<": ">=", "<=": ">", ">": "<=", ">=": "<", "==": "!=", "!=": "=="}


def unknown(label, line=0):
    return E("unknown", label, line=line)


def S(_stmt, _line=0, **fields):
    fields["k"] = _stmt
    fields["line"] = _line
    return fields


def assigned_names(stmts):
    """Names a block may change (syntactically), including through calls and stores."""
    out = set()

    def expr(e):
        if not isinstance(e, E):
            return
        if e.op in ("assign", "store", "inc"):
            out.add(e.args[0])
        if e.op == "call":
            out.update(e.args[3])  # mutated argument names
            if e.args[1]:
                out.add(e.args[1])  # method receiver
        for a in e.args:
            if isinstance(a, E):
                expr(a)
            elif isinstance(a, (list, tuple)):
                for x in a:
                    expr(x)

    def walk(block):
        for s in block:
            k = s["k"]
            if k == "assign":
                out.add(s["name"])
                expr(s["expr"])
            elif k == "havoc":
                out.update(s["names"])
            elif k in ("expr", "return", "assert"):
                expr(s.get("expr"))
            elif k == "if":
                expr(s["cond"])
                walk(s["then"])
                walk(s["else"])
            elif k == "loop":
                walk(s["init"])
                expr(s["cond"])
                walk(s["body"])
                walk(s["step"])
                walk(s["orelse"])
                walk(s["pre"])
            elif k == "block":
                walk(s["body"])
    walk(stmts)
    return out


def expr_names(e, out=None):
    out = set() if out is None else out
    if not isinstance(e, E):
        return out
    if e.op in ("var", "assign", "store", "inc", "index") and isinstance(e.args[0], str):
        out.add(e.args[0])
    if e.op == "method" and isinstance(e.args[0], str):
        out.add(e.args[0])
    for a in e.args:
        if isinstance(a, E):
            expr_names(a, out)
        elif isinstance(a, (list, tuple)):
            for x in a:
                expr_names(x, out)
    return out


def control_names(loop):
    """Variables that decide a loop's control flow: those in its condition and in every branch condition of
    its body, closed under the assignments that feed them."""
    names = expr_names(loop["cond"])
    assigns = []

    def walk(block):
        for st in block:
            k = st["k"]
            if k == "assign":
                assigns.append((st["name"], expr_names(st["expr"])))
            elif k in ("expr", "return", "assert") and st.get("expr") is not None:
                e = st["expr"]
                assigns.append((None, expr_names(e)))
                if k == "assert":
                    names.update(expr_names(e))
            elif k == "if":
                names.update(expr_names(st["cond"]))
                walk(st["then"])
                walk(st["else"])
            elif k == "loop":
                names.update(expr_names(st["cond"]))
                walk(st["init"])
                walk(st["pre"])
                walk(st["body"])
                walk(st["step"])
            elif k in ("block",):
                walk(st["body"])
            elif k == "try":
                walk(st["body"])
                for h in st["handlers"]:
                    walk(h)
    walk(loop["body"])
    walk(loop["step"])
    changed = True
    while changed:
        changed = False
        for target, deps in assigns:
            if target is None:
                # expression statements (x += …, a[i] = …, v.push(…)) touch the names they mention
                if deps & names and not deps <= names:
                    names.update(deps)
                    changed = True
            elif target in names and not deps <= names:
                names.update(deps)
                changed = True
    return names


def expr_text(e, hidden=None):
    """Readable infix text for ranking functions and invariants."""
    hidden = hidden or {}
    if not isinstance(e, E):
        return "?"
    op, a = e.op, e.args
    if op == "num":
        return str(a[0])
    if op == "real":
        return repr(a[0])
    if op == "bool":
        return "true" if a[0] else "false"
    if op == "var":
        return hidden.get(a[0], a[0].split("@")[0].lstrip("§"))
    if op == "len":
        return f"len({expr_text(a[0], hidden)})"
    if op == "un":
        return f"{a[0]}{expr_text(a[1], hidden)}" if a[0] == "-" else f"{a[0]} {expr_text(a[1], hidden)}"
    if op == "bin":
        if a[0] in ("-", "+") and isinstance(a[2], E) and a[2].op == "num" and a[2].args[0] == 0:
            return expr_text(a[1], hidden)
        return f"{_paren(a[1], hidden)} {a[0]} {_paren(a[2], hidden)}"
    if op == "index":
        return f"{a[0]}[{expr_text(a[1], hidden)}]"
    return "…"


def _paren(e, hidden):
    text = expr_text(e, hidden)
    return f"({text})" if isinstance(e, E) and e.op == "bin" else text


# --------------------------------------------------------------------------------------------
# Python front end
# --------------------------------------------------------------------------------------------

PY_BINOPS = {
    ast.Add: "+", ast.Sub: "-", ast.Mult: "*", ast.Div: "/", ast.FloorDiv: "//", ast.Mod: "%", ast.Pow: "**",
}
PY_CMP = {ast.Eq: "==", ast.NotEq: "!=", ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">=",
          ast.Is: "==", ast.IsNot: "!="}
PY_MUTATORS = {"append": "push", "pop": "pop", "clear": "clear", "extend": "grow", "insert": "grow",
               "remove": "shrink", "sort": "shuffle", "reverse": "shuffle"}


class PythonFrontend:
    def __init__(self, source):
        self.source = source
        try:
            self.tree = ast.parse(source)
        except SyntaxError as err:
            raise AnalysisError(f"Python 구문 오류 ({err.lineno}행): {err.msg}") from err
        self.lines = source.splitlines()

    def text(self, node):
        try:
            seg = ast.get_source_segment(self.source, node)
        except Exception:  # pragma: no cover - defensive
            seg = None
        return " ".join((seg or "").split())[:160]

    def functions(self):
        out = []

        def visit(node, prefix):
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    fn = self.function(child)
                    fn["name"] = prefix + child.name
                    out.append(fn)
                    visit(child, prefix + child.name + ".")
                elif isinstance(child, ast.ClassDef):
                    visit(child, prefix + child.name + ".")
                else:
                    visit(child, prefix)
        visit(self.tree, "")
        top = [s for s in self.tree.body
               if not isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Import, ast.ImportFrom))]
        if any(isinstance(n, (ast.If, ast.While, ast.For, ast.Assert)) for s in top for n in ast.walk(s)):
            out.append({
                "name": "<모듈 코드>", "line": top[0].lineno, "endLine": top[-1].end_lineno or top[-1].lineno,
                "params": [], "body": self.block(top), "module": True,
            })
        out.sort(key=lambda f: f["line"])
        return out

    def function(self, node):
        arrays = self.array_like(node)
        params = []
        args = node.args
        positional = args.posonlyargs + args.args
        defaults = [None] * (len(positional) - len(args.defaults)) + list(args.defaults)
        for arg, default in zip(positional, defaults):
            if arg.arg in ("self", "cls"):
                continue
            params.append(self.param(arg, default, arrays))
        for arg, default in zip(args.kwonlyargs, args.kw_defaults):
            params.append(self.param(arg, default, arrays))
        start = min([node.lineno] + [d.lineno for d in node.decorator_list])
        return {"name": node.name, "line": node.lineno, "startLine": start,
                "endLine": node.end_lineno or node.lineno, "params": params, "body": self.block(node.body)}

    def param(self, arg, default, arrays):
        ann = self.text(arg.annotation) if arg.annotation is not None else ""
        sort = "int"
        low = ann.lower()
        if low in ("bool",):
            sort = "bool"
        elif low in ("float",):
            sort = "real"
        elif low.startswith(("list", "tuple", "sequence", "str", "bytes", "typing.list")) or low in ("list", "str"):
            sort = "array"
        elif low.startswith(("dict", "set")):
            sort = "opaque"
        elif not ann:
            if isinstance(default, ast.Constant):
                if isinstance(default.value, bool):
                    sort = "bool"
                elif isinstance(default.value, float):
                    sort = "real"
                elif isinstance(default.value, str):
                    sort = "array"
            if isinstance(default, (ast.List, ast.Tuple)) or arg.arg in arrays:
                sort = "array"
        elem = "int"
        m = re.match(r"(?:list|tuple|sequence)\[(\w+)", low)
        if m and m.group(1) in ("float",):
            elem = "real"
        elif m and m.group(1) == "bool":
            elem = "bool"
        return {"name": arg.arg, "type": ann or "", "sort": sort, "elem": elem, "nonneg": False,
                "string": low.startswith("str")}

    @staticmethod
    def array_like(fn):
        names = set()
        for n in ast.walk(fn):
            if isinstance(n, ast.Subscript) and isinstance(n.value, ast.Name):
                names.add(n.value.id)
            elif isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in ("len", "sum", "sorted") \
                    and n.args and isinstance(n.args[0], ast.Name):
                names.add(n.args[0].id)
            elif isinstance(n, ast.For) and isinstance(n.iter, ast.Name):
                names.add(n.iter.id)
            elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name) \
                    and n.func.attr in PY_MUTATORS:
                names.add(n.func.value.id)
        return names

    # ---- statements ----

    def block(self, body):
        out = []
        for s in body:
            out.extend(self.stmt(s))
        return out

    def span(self, body):
        if not body:
            return None
        return [body[0].lineno, max((s.end_lineno or s.lineno) for s in body)]

    def targets_names(self, target):
        return [n.id for n in ast.walk(target) if isinstance(n, ast.Name)]

    def stmt(self, s):
        line = s.lineno
        if isinstance(s, (ast.Global, ast.Nonlocal)):
            return [S("global", line, names=list(s.names))]
        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Import, ast.ImportFrom,
                          ast.Pass)):
            return []
        if isinstance(s, ast.Expr):
            return [S("expr", line, expr=self.expr(s.value))]
        if isinstance(s, ast.Assign):
            value = s.value
            out = []
            for target in s.targets:
                out.extend(self.assign(target, value, line))
            return out
        if isinstance(s, ast.AnnAssign):
            if s.value is None:
                return []
            return self.assign(s.target, s.value, line)
        if isinstance(s, ast.AugAssign):
            op = PY_BINOPS.get(type(s.op))
            if isinstance(s.target, ast.Name):
                rhs = E("bin", op, E("var", s.target.id, line=line), self.expr(s.value), line=line) if op \
                    else unknown("bitop", line)
                return [S("assign", line, name=s.target.id, expr=rhs)]
            if isinstance(s.target, ast.Subscript) and isinstance(s.target.value, ast.Name):
                base = s.target.value.id
                idx = self.expr(s.target.slice)
                cur = E("index", base, idx, line=line)
                rhs = E("bin", op, cur, self.expr(s.value), line=line) if op else unknown("bitop", line)
                return [S("expr", line, expr=E("store", base, idx, rhs, line=line))]
            return [S("havoc", line, names=self.targets_names(s.target))]
        if isinstance(s, ast.If):
            is_elif = False
            return [self.if_stmt(s, is_elif)]
        if isinstance(s, ast.While):
            return [S("loop", line, kind="while", text=self.text(s.test), init=[], pre=[], cond=self.expr(s.test),
                      body=self.block(s.body), step=[], orelse=self.block(s.orelse), span=self.span(s.body))]
        if isinstance(s, ast.For):
            return [self.for_stmt(s)]
        if isinstance(s, ast.Return):
            return [S("return", line, expr=self.expr(s.value) if s.value is not None else None)]
        if isinstance(s, ast.Break):
            return [S("break", line)]
        if isinstance(s, ast.Continue):
            return [S("continue", line)]
        if isinstance(s, ast.Raise):
            return [S("raise", line)]
        if isinstance(s, ast.Assert):
            return [S("assert", line, expr=self.expr(s.test), text=self.text(s.test))]
        if isinstance(s, (ast.With, ast.AsyncWith)):
            return self.block(s.body)
        if isinstance(s, ast.Try) or type(s).__name__ == "TryStar":
            body = self.block(s.body)
            changed = sorted(assigned_names(body))
            handlers = [[S("havoc", h.lineno, names=changed)] + self.block(h.body) for h in s.handlers]
            out = [S("try", line, body=body + self.block(s.orelse), handlers=handlers)]
            return out + self.block(s.finalbody)
        if isinstance(s, ast.Delete):
            return [S("havoc", line, names=[n for t in s.targets for n in self.targets_names(t)])]
        # match statements and anything else: whatever it assigns becomes unknown
        names = sorted({n.id for n in ast.walk(s) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)})
        return [S("havoc", line, names=names, approx=True)]

    def if_stmt(self, s, is_elif):
        orelse = s.orelse
        if len(orelse) == 1 and isinstance(orelse[0], ast.If) and orelse[0].col_offset == s.col_offset \
                and self.lines[orelse[0].lineno - 1].lstrip().startswith("elif"):
            else_block = [self.if_stmt(orelse[0], True)]
            else_span = None
            else_line = orelse[0].lineno
        else:
            else_block = self.block(orelse)
            else_span = self.span(orelse)
            else_line = self._else_line(s) if orelse else None
        return S("if", s.lineno, kind="elif" if is_elif else "if", cond=self.expr(s.test), text=self.text(s.test),
                 then=self.block(s.body), **{"else": else_block}, thenSpan=self.span(s.body), elseSpan=else_span,
                 elseLine=else_line)

    def _else_line(self, s):
        first = s.orelse[0].lineno
        for ln in range(first, s.lineno, -1):
            if self.lines[ln - 1].strip().startswith("else"):
                return ln
        return first

    def assign(self, target, value, line):
        if isinstance(target, ast.Name):
            return [S("assign", line, name=target.id, expr=self.expr(value))]
        if isinstance(target, ast.Attribute):
            name = self.dotted(target)
            if name:
                return [S("assign", line, name=name, expr=self.expr(value))]
        if isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name) \
                and not isinstance(target.slice, ast.Slice):
            return [S("expr", line, expr=E("store", target.value.id, self.expr(target.slice), self.expr(value),
                                             line=line))]
        if isinstance(target, (ast.Tuple, ast.List)) and isinstance(value, (ast.Tuple, ast.List)) \
                and len(target.elts) == len(value.elts) and all(isinstance(t, ast.Name) for t in target.elts):
            temps = [f"§tmp{line}_{i}" for i in range(len(target.elts))]
            out = [S("assign", line, name=t, expr=self.expr(v)) for t, v in zip(temps, value.elts)]
            out += [S("assign", line, name=t.id, expr=E("var", tmp, line=line)) for t, tmp in zip(target.elts, temps)]
            return out
        out = [S("expr", line, expr=self.expr(value))]
        return out + [S("havoc", line, names=self.targets_names(target))]

    def for_stmt(self, s):
        line = s.lineno
        body = self.block(s.body)
        orelse = self.block(s.orelse)
        it = s.iter
        span = self.span(s.body)
        text = f"{self.text(s.target)} in {self.text(it)}"
        if isinstance(it, ast.Call) and isinstance(it.func, ast.Name) and it.func.id == "range" \
                and 1 <= len(it.args) <= 3 and isinstance(s.target, ast.Name):
            a = [self.expr(x) for x in it.args]
            start, stop, step = (E("num", 0), a[0], E("num", 1)) if len(a) == 1 else \
                (a[0], a[1], a[2] if len(a) == 3 else E("num", 1))
            return range_loop(line, "for", text, s.target.id, start, stop, step, False, body, orelse, span,
                              stop_text=self.text(it.args[0] if len(it.args) == 1 else it.args[1]))
        target_names = self.targets_names(s.target)
        seq = it
        index_name = None
        if isinstance(it, ast.Call) and isinstance(it.func, ast.Name) and it.func.id == "enumerate" and it.args \
                and isinstance(s.target, ast.Tuple) and len(s.target.elts) == 2 \
                and isinstance(s.target.elts[0], ast.Name):
            seq = it.args[0]
            index_name = s.target.elts[0].id
            elem_target = s.target.elts[1]
        else:
            elem_target = s.target
        seq_name = seq.id if isinstance(seq, ast.Name) else None
        elem_name = elem_target.id if isinstance(elem_target, ast.Name) else None
        havoc = [n for n in target_names if n not in (elem_name, index_name)]
        return each_loop(line, "for", text, seq_name, self.expr(seq) if seq_name is None else None,
                         elem_name, index_name, havoc, body, orelse, span)

    # ---- expressions ----

    def dotted(self, node):
        parts = []
        while isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        if isinstance(node, ast.Name):
            parts.append(node.id)
            return ".".join(reversed(parts))
        return None

    def expr(self, n):
        line = getattr(n, "lineno", 0)
        if isinstance(n, ast.Constant):
            v = n.value
            if isinstance(v, bool):
                return E("bool", v, line=line)
            if isinstance(v, int):
                return E("num", v, line=line)
            if isinstance(v, float):
                return E("real", v, line=line)
            if isinstance(v, str):
                return E("str", v, line=line)
            return unknown(repr(v), line)
        if isinstance(n, ast.Name):
            return E("var", n.id, line=line)
        if isinstance(n, ast.Attribute):
            name = self.dotted(n)
            return E("var", name, line=line) if name else unknown(self.text(n), line)
        if isinstance(n, ast.BinOp):
            op = PY_BINOPS.get(type(n.op))
            if op == "*" and isinstance(n.left, ast.List) and len(n.left.elts) == 1:
                return E("fill", self.expr(n.left.elts[0]), self.expr(n.right), line=line)
            if op is None:
                return unknown(self.text(n), line)
            return E("bin", op, self.expr(n.left), self.expr(n.right), line=line)
        if isinstance(n, ast.UnaryOp):
            if isinstance(n.op, ast.Not):
                return E("un", "not", self.expr(n.operand), line=line)
            if isinstance(n.op, ast.USub):
                return E("un", "-", self.expr(n.operand), line=line)
            if isinstance(n.op, ast.UAdd):
                return self.expr(n.operand)
            return unknown(self.text(n), line)
        if isinstance(n, ast.BoolOp):
            op = "and" if isinstance(n.op, ast.And) else "or"
            out = self.expr(n.values[0])
            for v in n.values[1:]:
                out = E("bin", op, out, self.expr(v), line=line)
            return out
        if isinstance(n, ast.Compare):
            parts = []
            left = n.left
            for op, right in zip(n.ops, n.comparators):
                parts.append(self.compare(op, left, right, line))
                left = right
            out = parts[0]
            for p in parts[1:]:
                out = E("bin", "and", out, p, line=line)
            return out
        if isinstance(n, ast.IfExp):
            return E("ite", self.expr(n.test), self.expr(n.body), self.expr(n.orelse), line=line)
        if isinstance(n, ast.Call):
            return self.call(n, line)
        if isinstance(n, ast.Subscript):
            if isinstance(n.value, ast.Name) and not isinstance(n.slice, ast.Slice):
                return E("index", n.value.id, self.expr(n.slice), line=line)
            return unknown(self.text(n), line)
        if isinstance(n, (ast.List, ast.Tuple)):
            return E("list", [self.expr(x) for x in n.elts], line=line)
        if isinstance(n, ast.NamedExpr) and isinstance(n.target, ast.Name):
            return E("assign", n.target.id, self.expr(n.value), line=line)
        return unknown(self.text(n), line)

    def compare(self, op, left, right, line):
        if isinstance(op, (ast.In, ast.NotIn)):
            if isinstance(right, (ast.List, ast.Tuple, ast.Set)) and right.elts:
                lhs = self.expr(left)
                out = None
                for x in right.elts:
                    eq = E("bin", "==", lhs, self.expr(x), line=line)
                    out = eq if out is None else E("bin", "or", out, eq, line=line)
                return out if isinstance(op, ast.In) else E("un", "not", out, line=line)
            return unknown(f"{self.text(left)} in …", line)
        sym = PY_CMP.get(type(op))
        if isinstance(right, ast.Constant) and right.value is None or isinstance(left, ast.Constant) and left.value is None:
            return unknown("None 비교", line)
        return E("bin", sym, self.expr(left), self.expr(right), line=line)

    def call(self, n, line):
        args = [self.expr(a) for a in n.args]
        f = n.func
        if isinstance(f, ast.Name):
            name = f.id
            if name == "len" and len(args) == 1:
                return E("len", args[0], line=line)
            if name in ("abs", "min", "max", "int", "float", "bool") and args:
                return E("builtin", name, args, line=line)
            mutated = [a.id for a in n.args if isinstance(a, ast.Name)]
            return E("call", name, None, args, mutated, line=line)
        if isinstance(f, ast.Attribute):
            recv = self.dotted(f.value)
            if recv and f.attr in PY_MUTATORS:
                return E("method", recv, PY_MUTATORS[f.attr], args, line=line)
            if recv and recv.split(".")[0] == "math" and f.attr in ("floor", "ceil", "fabs") and args:
                return E("builtin", {"fabs": "abs"}.get(f.attr, f.attr), args, line=line)
            mutated = [a.id for a in n.args if isinstance(a, ast.Name)]
            owner = recv if recv and recv.split(".")[0] not in ("math", "random", "os", "sys", "time") else None
            return E("call", f"{recv or '…'}.{f.attr}", owner, args, mutated, line=line)
        return E("call", "…", None, args, [], line=line)


def range_loop(line, kind, text, var, start, stop, step, inclusive, body, orelse, span, stop_text="", rev=False):
    """``for var in range(start, stop, step)`` as a loop over a hidden counter."""
    c, hi, st = f"§{var}@{line}", f"§stop@{line}", f"§step@{line}"
    pre = [S("assign", line, name=hi, expr=stop), S("assign", line, name=st, expr=step),
           S("assign", line, name=c, expr=start)]
    cv, hv, sv = E("var", c, line=line), E("var", hi, line=line), E("var", st, line=line)
    if rev:   # (start..stop).rev(): stop-1 down to start
        pre = [S("assign", line, name=hi, expr=start),
               S("assign", line, name=c, expr=E("bin", "-", stop, E("num", 0 if inclusive else 1), line=line)),
               S("assign", line, name=st, expr=E("num", -1))]
        cond = E("bin", ">=", cv, hv, line=line)
    elif inclusive:
        cond = E("bin", "<=", cv, hv, line=line)
    elif isinstance(step, E) and step.op == "num":
        cond = E("bin", "<" if step.args[0] > 0 else ">", cv, hv, line=line)
    else:
        cond = E("ite", E("bin", ">", sv, E("num", 0), line=line), E("bin", "<", cv, hv, line=line),
                 E("bin", ">", cv, hv, line=line), line=line)
    return S("loop", line, kind=kind, text=text, init=[], pre=pre, cond=cond,
             body=[S("assign", line, decl=True, name=var, expr=cv)] + body,
             step=[S("assign", line, name=c, expr=E("bin", "+", cv, sv, line=line))], orelse=orelse, span=span,
             hidden={c: var, hi: stop_text or "끝", st: "step"})


def each_loop(line, kind, text, seq_name, seq_expr, elem, index, havoc, body, orelse, span):
    """``for elem in seq`` (optionally with an index) over an array or an unknown collection."""
    c, n = f"§i@{line}", f"§n@{line}"
    pre = []
    if seq_name:
        pre.append(S("assign", line, name=n, expr=E("len", E("var", seq_name, line=line), line=line)))
    else:
        if seq_expr is not None:
            pre.append(S("expr", line, expr=seq_expr))
        pre.append(S("assign", line, name=n, expr=E("count", f"반복 횟수({line}행)", line=line)))
    pre.append(S("assign", line, name=c, expr=E("num", 0)))
    cv = E("var", c, line=line)
    first = []
    if elem:
        first.append(S("assign", line, decl=True, name=elem, expr=E("index", seq_name, cv, line=line) if seq_name
                       else unknown(f"{elem}({line}행 원소)", line)))
    if index:
        first.append(S("assign", line, decl=True, name=index, expr=cv))
    if havoc:
        first.append(S("havoc", line, decl=True, names=havoc))
    return S("loop", line, kind=kind, text=text, init=[], pre=pre,
             cond=E("bin", "<", cv, E("var", n, line=line), line=line),
             body=first + body, step=[S("assign", line, name=c, expr=E("bin", "+", cv, E("num", 1), line=line))],
             orelse=orelse, span=span, hidden={c: "반복 위치", n: f"len({seq_name})" if seq_name else "원소 수"})


# --------------------------------------------------------------------------------------------
# Brace-language front end (C, C++, Java, JavaScript, Rust)
# --------------------------------------------------------------------------------------------

TOKEN = re.compile(r"""
    (?P<ws>\s+)
  | (?P<num>0[xX][0-9a-fA-F_]+[a-zA-Z0-9_]*|0[bB][01_]+[a-zA-Z0-9_]*|\d[\d_]*(?:\.\d[\d_]*)?(?:[eE][+-]?\d+)?[a-zA-Z0-9_]*)
  | (?P<id>[A-Za-z_$][A-Za-z0-9_$]*)
  | (?P<str>"(?:\\.|[^"\\\n])*"|`(?:\\.|[^`\\])*`)
  | (?P<chr>'(?:\\.[^']*|[^'\\\n])')
  | (?P<life>'[A-Za-z_]\w*)
  | (?P<op>>>=|<<=|\.\.\.|\.\.=|===|!==|==|!=|<=|>=|&&|\|\||\+\+|--|\+=|-=|\*=|/=|%=|&=|\|=|\^=|->|=>|::|\.\.|<<|[{}()\[\];,.<>+\-*/%=!&|^~?:#@])
  | (?P<bad>.)
""", re.X | re.S)

COMMENT = re.compile(r"//[^\n]*|/\*.*?\*/", re.S)
STRINGISH = re.compile(r'"(?:\\.|[^"\\\n])*"|`(?:\\.|[^`\\])*`|\'(?:\\.|[^\'\\\n])\'')

KEYWORDS = {
    "if", "else", "while", "for", "do", "switch", "case", "default", "return", "break", "continue", "goto",
    "try", "catch", "finally", "throw", "throws", "new", "delete", "sizeof", "typeof", "instanceof", "loop",
    "match", "fn", "let", "const", "var", "static", "struct", "enum", "class", "impl", "trait", "mod", "use",
    "pub", "in", "of", "as", "where", "unsafe", "async", "await", "yield", "function", "synchronized",
}
TYPE_WORDS = {
    "int", "long", "short", "char", "signed", "unsigned", "float", "double", "bool", "boolean", "void", "auto",
    "size_t", "ssize_t", "byte", "const", "static", "final", "volatile", "register", "mutable", "constexpr",
    "inline", "extern", "struct", "var", "String", "string", "Integer", "Long", "Double", "Boolean",
}
INT_TYPES = re.compile(r"^(?:int|long|short|char|signed|unsigned|size_t|ssize_t|byte|auto|var|Integer|Long|Short|"
                       r"Character|Byte|[iu](?:8|16|32|64|128|size)|u?int\d*_t|ptrdiff_t|long long)$")
REAL_TYPES = {"float", "double", "f32", "f64", "Float", "Double"}
BOOL_TYPES = {"bool", "boolean", "Boolean", "_Bool"}
ARRAY_TYPES = re.compile(r"\[|\b(?:vector|Vec|VecDeque|List|ArrayList|LinkedList|array|deque|String|string|str|"
                         r"Array|span|ArrayDeque)\b")
LEN_METHODS = {"len", "size", "length", "count"}
MUT_METHODS = {
    "push": "push", "push_back": "push", "add": "push", "append": "push", "emplace_back": "push", "offer": "push",
    "pop": "pop", "pop_back": "pop", "poll": "pop", "clear": "clear", "insert": "grow", "extend": "grow",
    "addAll": "grow", "remove": "shrink", "erase": "shrink", "sort": "shuffle", "reverse": "shuffle",
    "swap": "shuffle", "fill": "shuffle", "set": "shuffle", "truncate": "shrink", "retain": "shrink",
    "unshift": "push", "shift": "pop", "splice": "shuffle",
}
EXIT_CALLS = {"exit", "abort", "System.exit", "std::process::exit", "process::exit", "std::abort", "std::exit",
              "process.exit"}
ABORT_MACROS = {"panic", "unreachable", "todo", "unimplemented"}
PRINT_MACROS = {"println", "print", "eprintln", "eprint", "dbg", "write", "writeln"}
ASSERT_MACROS = {"assert", "debug_assert"}


class Tok:
    __slots__ = ("kind", "text", "line", "pos", "end")

    def __init__(self, kind, text, line, pos, end):
        self.kind, self.text, self.line, self.pos, self.end = kind, text, line, pos, end

    def __repr__(self):  # pragma: no cover
        return f"{self.text}@{self.line}"


def tokenize(source):
    def blank(m):
        return re.sub(r"[^\n]", " ", m.group(0))

    # Strings first so a "//" inside a string is not taken for a comment.
    pieces = []
    last = 0
    for m in re.finditer(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\\n])*"|`(?:\\.|[^`\\])*`', source, re.S):
        pieces.append(source[last:m.start()])
        text = m.group(0)
        pieces.append(blank(m) if text.startswith("/") else text)
        last = m.end()
    pieces.append(source[last:])
    clean = "".join(pieces)
    tokens = []
    line = 1
    for m in TOKEN.finditer(clean):
        kind = m.lastgroup
        text = m.group(0)
        if kind == "ws":
            line += text.count("\n")
            continue
        if kind in ("bad", "life"):
            continue
        tokens.append(Tok(kind, text, line, m.start(), m.end()))
        line += text.count("\n")
    return tokens, clean


def parse_number(text):
    t = text.replace("_", "")
    try:
        if t[:2].lower() == "0x":
            return int(re.match(r"0[xX][0-9a-fA-F]+", t).group(0), 16), False
        if t[:2].lower() == "0b":
            return int(re.match(r"0[bB][01]+", t).group(0), 2), False
        m = re.match(r"\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", t)
        core = m.group(0)
        suffix = t[len(core):].lower()
        if "." in core or "e" in core.lower() or suffix in ("f", "d", "f32", "f64"):
            return float(core), True
        return int(core), False
    except (AttributeError, ValueError):
        return 0, False


class ParseFail(Exception):
    pass


BINARY = [  # (operators, precedence); higher binds tighter
    (("||",), 1), (("&&",), 2), (("|",), 3), (("^",), 4), (("&",), 5), (("==", "!=", "===", "!=="), 6),
    (("<", "<=", ">", ">="), 7), (("<<", ">>"), 8), (("+", "-"), 9), (("*", "/", "%"), 10),
]
PREC = {op: p for ops, p in BINARY for op in ops}
ASSIGN_OPS = {"=", "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=", "<<=", ">>="}


class BraceFrontend:
    def __init__(self, source, language):
        self.source = source
        self.lang = language
        self.rust = language == "rust"
        self.js = language == "javascript"
        self.toks, self.clean = tokenize(source)
        self.i = 0

    # ---- token helpers ----
    def peek(self, k=0):
        j = self.i + k
        return self.toks[j] if j < len(self.toks) else None

    def at(self, text, k=0):
        t = self.peek(k)
        return t is not None and t.text == text

    def next(self):
        t = self.peek()
        if t is None:
            raise ParseFail("파일 끝")
        self.i += 1
        return t

    def expect(self, text):
        t = self.next()
        if t.text != text:
            raise ParseFail(f"{t.line}행: '{text}' 대신 '{t.text}'")
        return t

    def line(self):
        t = self.peek()
        return t.line if t else (self.toks[-1].line if self.toks else 1)

    def match_close(self, j):
        """Index of the bracket closing toks[j]."""
        pairs = {"(": ")", "[": "]", "{": "}"}
        opener = self.toks[j].text
        closer = pairs[opener]
        depth = 0
        for k in range(j, len(self.toks)):
            t = self.toks[k].text
            if t == opener:
                depth += 1
            elif t == closer:
                depth -= 1
                if depth == 0:
                    return k
        return len(self.toks) - 1

    def span_text(self, a, b):
        if a > b or a >= len(self.toks):
            return ""
        return " ".join(self.clean[self.toks[a].pos:self.toks[min(b, len(self.toks) - 1)].end].split())[:160]

    # ---- functions ----
    def functions(self):
        out = []
        n = len(self.toks)
        j = 0
        while j < n:
            t = self.toks[j]
            fn = None
            try:
                if self.rust and t.text == "fn" and j + 1 < n and self.toks[j + 1].kind == "id":
                    fn = self.rust_fn(j)
                elif self.js and t.text == "function":
                    fn = self.js_fn(j)
                elif t.kind == "id" and t.text not in KEYWORDS and j + 1 < n and self.toks[j + 1].text == "(" \
                        and not self.rust:
                    fn = self.c_fn(j)
            except ParseFail:
                fn = None
            if fn:
                out.append(fn[0])
                j = fn[1] + 1
                if len(out) >= MAX_FUNCTIONS:
                    break
                continue
            j += 1
        return out

    def body_at(self, j):
        """Parse the block at toks[j] == '{'; returns (stmts, close index)."""
        close = self.match_close(j)
        save = self.i
        self.i = j
        try:
            body = self.block()
        finally:
            self.i = save
        return body, close

    def rust_fn(self, j):
        name = self.toks[j + 1].text
        k = j + 2
        if k < len(self.toks) and self.toks[k].text == "<":
            k = self.skip_angles(k)
        if k >= len(self.toks) or self.toks[k].text != "(":
            return None
        close = self.match_close(k)
        params = [p for p in (self.rust_param(g) for g in self.split_groups(k + 1, close)) if p]
        m = close + 1
        while m < len(self.toks) and self.toks[m].text not in ("{", ";"):
            m += 1
        if m >= len(self.toks) or self.toks[m].text != "{":
            return None
        body, end = self.body_at(m)
        return {"name": name, "line": self.toks[j].line, "endLine": self.toks[end].line, "params": params,
                "body": body}, end

    def js_fn(self, j):
        k = j + 1
        name = "<익명 함수>"
        if k < len(self.toks) and self.toks[k].kind == "id":
            name = self.toks[k].text
            k += 1
        if k >= len(self.toks) or self.toks[k].text != "(":
            return None
        close = self.match_close(k)
        if close + 1 >= len(self.toks) or self.toks[close + 1].text != "{":
            return None
        params = [self.c_param(g) for g in self.split_groups(k + 1, close)]
        body, end = self.body_at(close + 1)
        return {"name": name, "line": self.toks[j].line, "endLine": self.toks[end].line,
                "params": [p for p in params if p], "body": body}, end

    def c_fn(self, j):
        prev = self.toks[j - 1] if j > 0 else None
        if prev is None:
            if not self.js:
                return None
        elif prev.text in ("new", ".", "->", "=", "return", ",", "(", "!", "&&", "||", "?", ":") \
                or prev.kind in ("num", "str"):
            return None
        elif not (prev.kind == "id" or prev.text in (">", ">>", "*", "&", "]", "~", "::")
                  or (self.js and prev.text in ("{", "}", ";"))):
            return None
        close = self.match_close(j + 1)
        m = close + 1
        # qualifiers between ')' and '{'
        while m < len(self.toks) and self.toks[m].text not in ("{", ";", "=", ")", "}"):
            if self.toks[m].text == ":" and not self.js:  # C++ constructor initializer list
                while m < len(self.toks) and self.toks[m].text != "{":
                    if self.toks[m].text in ("(", "["):
                        m = self.match_close(m)
                    m += 1
                break
            if self.toks[m].text in ("(", "["):
                m = self.match_close(m)
            m += 1
        if m >= len(self.toks) or self.toks[m].text != "{":
            return None
        params = [self.c_param(g) for g in self.split_groups(j + 2, close)]
        body, end = self.body_at(m)
        name = self.toks[j].text
        if prev is not None and prev.text == "::" and j >= 2:
            name = f"{self.toks[j - 2].text}::{name}"
        return {"name": name, "line": self.toks[j].line, "endLine": self.toks[end].line,
                "params": [p for p in params if p], "body": body}, end

    def skip_angles(self, k):
        depth = 0
        while k < len(self.toks):
            t = self.toks[k].text
            if t == "<":
                depth += 1
            elif t == ">":
                depth -= 1
            elif t == ">>":
                depth -= 2
            elif t in ("{", ";"):
                return k
            k += 1
            if depth <= 0:
                return k
        return k

    def split_groups(self, a, b):
        groups, cur, depth = [], [], 0
        for k in range(a, b):
            t = self.toks[k]
            if t.text in ("(", "[", "{", "<"):
                depth += 1
            elif t.text in (")", "]", "}", ">"):
                depth -= 1
            elif t.text == ">>":
                depth -= 2
            if t.text == "," and depth <= 0:
                if cur:
                    groups.append(cur)
                cur = []
                continue
            cur.append(t)
        if cur:
            groups.append(cur)
        return groups

    def type_info(self, words, text):
        info = {"sort": "opaque", "elem": "int", "nonneg": False, "string": False}
        base = [w for w in words if w not in ("const", "final", "static", "mut", "volatile", "&", "*", "dyn", "impl",
                                              "register", "struct", "std", "::")]
        joined = " ".join(words)
        if ARRAY_TYPES.search(text):
            info["sort"] = "array"
            info["string"] = bool(re.search(r"\b(?:String|string|str)\b", text)) or "char *" in joined
            inner = re.search(r"<\s*([A-Za-z_][\w:]*)|\[\s*([A-Za-z_]\w*)", text)
            name = (inner.group(1) or inner.group(2)) if inner else (base[0] if base else "int")
            name = name.split("::")[-1]
            info["elem"] = "real" if name in REAL_TYPES else "bool" if name in BOOL_TYPES else "int"
            return info
        if "*" in words and "char" in words:
            info.update(sort="array", string=True)
            return info
        last = base[-1] if base else ""
        if any(w in BOOL_TYPES for w in base):
            info["sort"] = "bool"
        elif any(w in REAL_TYPES for w in base):
            info["sort"] = "real"
        elif base and (INT_TYPES.match(last) or all(INT_TYPES.match(w) for w in base)):
            info["sort"] = "int"
            info["nonneg"] = "unsigned" in base or bool(re.match(r"^(?:u(?:8|16|32|64|128|size)|size_t|uint\d*_t)$",
                                                                  last))
        elif not words or self.js:
            info["sort"] = "int"
        return info

    def c_param(self, group):
        texts = [t.text for t in group]
        if "=" in texts:
            group = group[:texts.index("=")]
            texts = texts[:texts.index("=")]
        if not group or texts == ["void"] or texts == ["..."]:
            return None
        arr = False
        while texts and texts[-1] in ("]",):
            arr = True
            group = group[:-2] if len(group) >= 2 and texts[-2] == "[" else group[:-3]
            texts = [t.text for t in group]
        names = [t for t in group if t.kind == "id" and t.text not in TYPE_WORDS]
        if not names:
            return None
        name = names[-1].text
        type_words = [t.text for t in group if t is not names[-1]]
        type_text = " ".join(type_words) + (" []" if arr else "")
        info = self.type_info(type_words, type_text)
        if self.js and not type_words:
            info["sort"] = "int"
        return {"name": name, "type": type_text.strip(), **info}

    def rust_param(self, group):
        texts = [t.text for t in group]
        if "self" in texts and ":" not in texts:
            return None
        if ":" not in texts:
            return None
        colon = texts.index(":")
        pattern = [t for t in group[:colon] if t.text != "mut"]
        if len(pattern) != 1 or pattern[0].kind != "id":
            return None
        type_toks = group[colon + 1:]
        type_words = [t.text for t in type_toks]
        type_text = self.clean[type_toks[0].pos:type_toks[-1].end] if type_toks else ""
        info = self.type_info(type_words, type_text)
        info["mutable"] = "&" in type_words and "mut" in type_words
        return {"name": pattern[0].text, "type": " ".join(type_text.split()), **info}

    # ---- statements ----
    def block(self):
        self.expect("{")
        out = []
        while not self.at("}"):
            if self.peek() is None:
                raise ParseFail("닫는 중괄호가 없습니다")
            out.extend(self.stmt())
        self.expect("}")
        return out

    def body_stmt(self):
        """A statement used as a branch or loop body; returns (stmts, [first line, last line])."""
        first = self.line()
        stmts = self.block() if self.at("{") else self.stmt()
        last = self.toks[self.i - 1].line if self.i > 0 else first
        if self.toks[self.i - 1].text == "}" and first != last:
            last = max(first, last - 1) if self.toks[self.i - 1].line != first else last
        return stmts, [first, last]

    def skip_statement(self):
        """Skip to the end of the current statement; returns the token span."""
        start = self.i
        depth = 0
        while self.peek() is not None:
            t = self.peek().text
            if t in ("(", "[", "{"):
                close = self.match_close(self.i)
                self.i = close + 1
                if t == "{" and depth == 0 and not self.at(";") and not self.at(")") and not self.at(","):
                    break
                continue
            if t in (")", "]", "}"):
                break
            self.i += 1
            if t == ";":
                break
        return start, self.i

    def havoc_span(self, a, b, line):
        names = set()
        for k in range(a, b):
            t = self.toks[k]
            if t.kind != "id":
                continue
            nxt = self.toks[k + 1].text if k + 1 < len(self.toks) else ""
            prv = self.toks[k - 1].text if k > 0 else ""
            if nxt in ASSIGN_OPS or nxt in ("++", "--") or prv in ("++", "--") or prv == "let" or \
                    (prv == "mut" and k > 1 and self.toks[k - 2].text in ("let", "&")) or \
                    (nxt == "." and k + 2 < len(self.toks) and self.toks[k + 2].text in MUT_METHODS):
                names.add(t.text)
        return S("havoc", line, names=sorted(names), approx=True)

    def stmt(self):
        t = self.peek()
        line = t.line
        x = t.text
        if x == "{":
            return [S("block", line, body=self.block())]
        if x == ";":
            self.next()
            return []
        if x == "if":
            return [self.if_stmt("if")]
        if x == "while":
            self.next()
            if self.rust and self.at("let"):
                a = self.i
                while self.peek() is not None and not self.at("{"):
                    self.i += 1
                cond = unknown(self.span_text(a, self.i - 1), line)
                text = "let " + self.span_text(a + 1, self.i - 1)
                havoc = self.havoc_pattern(a + 1)
            else:
                a = self.i
                cond = self.cond_expr()
                text = self.span_text(a, self.i - 1)
                havoc = []
            body, span = self.body_stmt()
            if havoc:
                body = [S("havoc", line, names=havoc)] + body
            return [S("loop", line, kind="while", text=self.strip_parens(text), init=[], pre=[], cond=cond, body=body,
                      step=[], orelse=[], span=span)]
        if x == "loop" and self.rust:
            self.next()
            body, span = self.body_stmt()
            return [S("loop", line, kind="loop", text="loop", init=[], pre=[], cond=E("bool", True), body=body,
                      step=[], orelse=[], span=span)]
        if x == "do":
            self.next()
            body, span = self.body_stmt()
            self.expect("while")
            a = self.i
            cond = self.cond_expr()
            text = self.span_text(a, self.i - 1)
            if self.at(";"):
                self.next()
            # do { B } while (c)  ==  B; while (c) { B }
            return [S("block", line, body=body),
                    S("loop", line, kind="do-while", text=self.strip_parens(text), init=[], pre=[], cond=cond,
                      body=body, step=[], orelse=[], span=span)]
        if x == "for":
            return [self.for_stmt()]
        if x == "return":
            self.next()
            if self.at(";") or self.at("}"):
                if self.at(";"):
                    self.next()
                return [S("return", line, expr=None)]
            e = self.expr_or_unknown()
            if self.at(";"):
                self.next()
            return [S("return", line, expr=e)]
        if x in ("break", "continue"):
            self.next()
            if self.peek() is not None and self.peek().kind == "id" and not self.at("}"):
                self.next()  # label
            if self.at(";"):
                self.next()
            return [S(x, line)]
        if x == "throw":
            self.skip_statement()
            return [S("raise", line)]
        if x in ("switch", "match"):
            a = self.i
            self.next()
            while self.peek() is not None and not self.at("{"):
                if self.at("("):
                    self.i = self.match_close(self.i)
                self.i += 1
            if self.at("{"):
                self.i = self.match_close(self.i) + 1
            st = self.havoc_span(a, self.i, line)
            st["note"] = f"{line}행 {x} 문은 분기별로 분석하지 않고 바뀌는 변수를 임의 값으로 둡니다."
            return [st]
        if x == "try":
            self.next()
            body = self.block()
            changed = sorted(assigned_names(body))
            handlers = []
            while self.at("catch"):
                self.next()
                if self.at("("):
                    self.i = self.match_close(self.i) + 1
                handlers.append([S("havoc", line, names=changed)] + self.block())
            out = [S("try", line, body=body, handlers=handlers)]
            if self.at("finally"):
                self.next()
                out.append(S("block", line, body=self.block()))
            return out
        if x == "assert" and self.lang == "java":
            self.next()
            a = self.i
            cond = self.expr_or_unknown()
            text = self.span_text(a, self.i - 1)
            if self.at(":"):
                self.skip_statement()
            elif self.at(";"):
                self.next()
            return [S("assert", line, expr=cond, text=text)]
        if self.rust and t.kind == "id" and self.at("!", 1):
            return self.rust_macro()
        if x in ("let", "const", "var") or (self.rust and x == "static"):
            return self.let_stmt()
        if x in ("case", "default"):
            self.skip_statement()
            return []
        if x in ("struct", "enum", "class", "impl", "fn", "use", "mod", "typedef", "using", "trait", "function",
                 "#", "template", "namespace", "package", "import"):
            self.skip_statement()
            return []
        if not self.rust and not self.js:
            decl = self.c_decl()
            if decl is not None:
                return decl
        a = self.i
        try:
            e = self.expr()
        except ParseFail:
            self.i = a
            s, b = self.skip_statement()
            return [self.havoc_span(s, b, line)]
        if self.at(";"):
            self.next()
        elif not self.at("}") and self.peek() is not None and self.peek().line == self.toks[self.i - 1].line \
                and not self.js:
            s, b = self.skip_statement()
            return [S("expr", line, expr=e), self.havoc_span(s, b, line)]
        return [S("expr", line, expr=e)]

    @staticmethod
    def strip_parens(text):
        text = text.strip()
        while text.startswith("(") and text.endswith(")"):
            depth = 0
            ok = True
            for k, ch in enumerate(text):
                depth += ch == "("
                depth -= ch == ")"
                if depth == 0 and k < len(text) - 1:
                    ok = False
                    break
            if not ok:
                break
            text = text[1:-1].strip()
        return text

    def havoc_pattern(self, k):
        names = []
        while k < len(self.toks) and self.toks[k].text not in ("=", "{"):
            t = self.toks[k]
            if t.kind == "id" and t.text not in ("mut", "ref", "Some", "Ok", "Err", "None") and t.text[:1].islower():
                names.append(t.text)
            k += 1
        return names

    def cond_expr(self):
        if self.rust:
            return self.expr(no_struct=True)
        self.expect("(")
        e = self.expr()
        self.expect(")")
        return e

    def if_stmt(self, kind):
        line = self.line()
        self.expect("if")
        havoc = []
        if self.rust and self.at("let"):
            a = self.i
            while self.peek() is not None and not self.at("{"):
                self.i += 1
            text = self.span_text(a, self.i - 1)
            cond = unknown(text, line)
            havoc = self.havoc_pattern(a + 1)
        else:
            a = self.i
            cond = self.cond_expr()
            text = self.strip_parens(self.span_text(a, self.i - 1))
        then, then_span = self.body_stmt()
        if havoc:
            then = [S("havoc", line, names=havoc)] + then
        else_block, else_span, else_line = [], None, None
        if self.at("else"):
            else_line = self.line()
            self.next()
            if self.at("if"):
                else_block = [self.if_stmt("else if")]
            else:
                else_block, else_span = self.body_stmt()
        return S("if", line, kind=kind, cond=cond, text=text, then=then, **{"else": else_block},
                 thenSpan=then_span, elseSpan=else_span, elseLine=else_line)

    def for_stmt(self):
        line = self.line()
        self.expect("for")
        if self.rust:
            a = self.i
            while self.peek() is not None and not self.at("in"):
                self.i += 1
            pattern = [t for t in self.toks[a:self.i] if t.kind == "id" and t.text != "mut"]
            pattern_text = self.span_text(a, self.i - 1)
            self.expect("in")
            b = self.i
            it = self.expr(no_struct=True)
            text = f"{pattern_text} in {self.span_text(b, self.i - 1)}"
            body, span = self.body_stmt()
            return self.iter_loop(line, text, pattern, it, body, span)
        self.expect("(")
        close = self.match_close(self.i - 1)
        texts = [t.text for t in self.toks[self.i:close]]
        depth = 0
        sep = None
        for k, tx in enumerate(texts):
            if tx in ("(", "[", "{"):
                depth += 1
            elif tx in (")", "]", "}"):
                depth -= 1
            elif depth == 0 and (tx == ":" or (self.js and tx in ("of", "in"))) and sep is None and ";" not in texts:
                sep = k
        if sep is not None:  # for (T x : xs) / for (const x of xs)
            pattern = [t for t in self.toks[self.i:self.i + sep] if t.kind == "id" and t.text not in TYPE_WORDS
                       and t.text not in ("let", "const", "var", "auto")]
            text = self.span_text(self.i, close - 1)
            self.i = self.i + sep + 1
            it = self.expr()
            self.i = close + 1
            body, span = self.body_stmt()
            return self.iter_loop(line, text, pattern[-1:] if pattern else [], it, body, span)
        text_all = self.span_text(self.i, close - 1)
        init = []
        if not self.at(";"):
            decl = None if self.js else self.c_decl(in_for=True)
            if decl is not None:
                init = decl
            elif self.at("let") or self.at("var") or self.at("const"):
                init = self.let_stmt(in_for=True)
            else:
                init = [S("expr", line, expr=e) for e in self.expr_list()]
        self.expect(";")
        if self.at(";"):
            cond, cond_text = E("bool", True), "true"
        else:
            a = self.i
            cond = self.expr()
            cond_text = self.span_text(a, self.i - 1)
        self.expect(";")
        step = [] if self.at(")") else [S("expr", line, expr=e) for e in self.expr_list()]
        self.expect(")")
        body, span = self.body_stmt()
        return S("loop", line, kind="for", text=text_all or cond_text, init=init, pre=[], cond=cond, body=body,
                 step=step, orelse=[], span=span)

    def iter_loop(self, line, text, pattern, it, body, span):
        names = [t.text for t in pattern]
        rev = False
        step_e = E("num", 1)
        if it.op == "method" and it.args[1] == "rev":
            rev, it = True, it.args[0]
        if it.op == "method" and it.args[1] == "step_by" and it.args[2]:
            step_e, it = it.args[2][0], it.args[0]
        if it.op == "range" and len(names) == 1:
            lo, hi, inclusive = it.args
            return range_loop(line, "for", text, names[0], lo, hi, step_e, inclusive, body, [], span,
                              stop_text=expr_text(hi), rev=rev)
        seq = it
        index = None
        enumerate_ = False
        while seq.op in ("method", "addr") and (seq.op == "addr" or seq.args[1] in ("iter", "iter_mut", "into_iter",
                                                                                     "enumerate", "chars", "bytes")):
            if seq.op == "method" and seq.args[1] == "enumerate":
                enumerate_ = True
            seq = seq.args[0]
        if enumerate_ and len(names) == 2:
            index, names = names[0], names[1:]
        seq_name = seq.args[0] if seq.op == "var" else None
        elem = names[0] if len(names) == 1 else None
        havoc = [] if elem else names
        return each_loop(line, "for", text, seq_name, None if seq_name else it, elem, index, havoc, body, [], span)

    def rust_macro(self):
        line = self.line()
        name = self.next().text
        self.expect("!")
        if not (self.at("(") or self.at("[") or self.at("{")):
            return []
        open_i = self.i
        close = self.match_close(open_i)
        if name in ABORT_MACROS:
            self.i = close + 1
            if self.at(";"):
                self.next()
            return [S("raise", line)]
        if name in ASSERT_MACROS or name in ("assert_eq", "assert_ne", "debug_assert_eq", "debug_assert_ne"):
            groups = self.split_groups(open_i + 1, close)
            exprs = []
            for g in groups[:2]:
                save = self.i
                self.i = self.toks.index(g[0])
                try:
                    exprs.append(self.expr())
                except ParseFail:
                    exprs.append(unknown("assert", line))
                self.i = save
            text = self.span_text(open_i + 1, close - 1)
            self.i = close + 1
            if self.at(";"):
                self.next()
            if name.endswith("_eq") and len(exprs) == 2:
                cond = E("bin", "==", exprs[0], exprs[1], line=line)
            elif name.endswith("_ne") and len(exprs) == 2:
                cond = E("bin", "!=", exprs[0], exprs[1], line=line)
            else:
                cond = exprs[0] if exprs else unknown("assert", line)
            return [S("assert", line, expr=cond, text=text)]
        self.i = close + 1
        if self.at(";"):
            self.next()
        if name in PRINT_MACROS:
            return [S("effect", line, kind="io", detail=f"{name}!")]
        return []

    def let_stmt(self, in_for=False):
        line = self.line()
        self.next()  # let / const / var / static
        if self.at("mut"):
            self.next()
        out = []
        while True:
            if self.peek() is None:
                break
            if self.at("(") or self.at("["):  # tuple / destructuring pattern
                close = self.match_close(self.i)
                names = [t.text for t in self.toks[self.i:close] if t.kind == "id" and t.text != "mut"]
                self.i = close + 1
                if self.at(":"):
                    self.skip_type()
                if self.at("="):
                    self.next()
                    out.append(S("expr", line, expr=self.expr_or_unknown()))
                out.append(S("havoc", line, decl=True, names=names))
            else:
                name = self.next().text
                type_text = ""
                if self.at(":"):
                    a = self.i + 1
                    self.skip_type()
                    type_text = self.span_text(a, self.i - 1)
                if self.at("="):
                    self.next()
                    e = self.expr_or_unknown()
                    if type_text and re.search(r"\bf(?:32|64)\b", type_text):
                        e = E("builtin", "float", [e], line=line)
                    out.append(S("assign", line, decl=True, name=name, expr=e))
                else:
                    out.append(S("havoc", line, decl=True, names=[name]))
            if self.at(","):
                self.next()
                continue
            break
        if self.rust and self.at("else"):  # let-else
            self.next()
            self.block()
        if not in_for and self.at(";"):
            self.next()
        return out

    def skip_type(self):
        self.next()  # ':'
        depth = 0
        while self.peek() is not None:
            t = self.peek().text
            if t in ("<", "(", "["):
                depth += 1
            elif t in (">", ")", "]"):
                if depth == 0:
                    break
                depth -= 1
            elif t == ">>":
                depth -= 2
            elif depth <= 0 and t in ("=", ";", ","):
                break
            self.i += 1

    def c_decl(self, in_for=False):
        """``Type a = e, b[n];`` (C, C++, Java). Returns statements or None if this is not a declaration."""
        start = self.i
        k = start
        words = []
        n = len(self.toks)
        while k < n:
            t = self.toks[k]
            if t.kind == "id" and t.text not in KEYWORDS | {"new"} - {"const", "static", "var"}:
                words.append(t.text)
                k += 1
                if k < n and self.toks[k].text == "<":
                    end = self.skip_angles(k)
                    words.extend(x.text for x in self.toks[k:end])
                    k = end
                continue
            if t.text in ("::", "*", "&", "&&") or (t.text == "[" and k + 1 < n and self.toks[k + 1].text == "]"):
                words.append(t.text)
                k += 2 if t.text == "[" else 1
                if t.text == "[":
                    words.append("]")
                continue
            break
        ids = [w for w in words if re.match(r"[A-Za-z_]", w)]
        if len(ids) < 2 or k >= n or words[-1] != ids[-1]:
            return None
        if self.toks[k].text not in ("=", ";", ",", "[", "(", "{", ":"):
            return None
        if self.toks[k].text == "(" and not in_for:
            # `foo bar(...)` could be a declaration with constructor arguments or a function prototype
            pass
        type_words = words[:-1]
        type_text = " ".join(type_words)
        if type_words and type_words[-1] in ("::", ".") or type_text in ("return", "else"):
            return None
        info = self.type_info(type_words, type_text)
        line = self.toks[start].line
        self.i = k - 1
        out = []
        while True:
            name_tok = self.next()
            name = name_tok.text
            dims = []
            while self.at("["):
                close = self.match_close(self.i)
                dims.append(self.span_text(self.i + 1, close - 1))
                save = self.i + 1
                self.i = save
                try:
                    dims[-1] = self.expr() if close > save else None
                except ParseFail:
                    dims[-1] = None
                self.i = close + 1
            is_array = info["sort"] == "array" or bool(dims)
            if self.at("="):
                self.next()
                if self.at("{"):
                    out.append(S("assign", line, decl=True, name=name, expr=self.brace_list()))
                else:
                    e = self.expr_or_unknown()
                    if info["sort"] == "real":
                        e = E("builtin", "float", [e], line=line)
                    out.append(S("assign", line, decl=True, name=name, expr=e))
            elif self.at("{"):
                out.append(S("assign", line, decl=True, name=name, expr=self.brace_list()))
            elif self.at("("):
                close = self.match_close(self.i)
                args = []
                for g in self.split_groups(self.i + 1, close):
                    save = self.i
                    self.i = self.toks.index(g[0])
                    try:
                        args.append(self.expr())
                    except ParseFail:
                        args.append(unknown("arg", line))
                    self.i = save
                self.i = close + 1
                if is_array and args:
                    out.append(S("assign", line, decl=True, name=name,
                                 expr=E("fill", args[1] if len(args) > 1 else E("num", 0), args[0], line=line)))
                else:
                    out.append(S("havoc", line, decl=True, names=[name]))
            elif dims and isinstance(dims[0], E):
                out.append(S("assign", line, decl=True, name=name, expr=E("fill", unknown(f"{name} 원소", line), dims[0],
                                                                 line=line)))
            else:
                out.append(S("havoc", line, decl=True, names=[name]) if not is_array else
                           S("assign", line, decl=True, name=name, expr=E("fill", unknown(f"{name} 원소", line),
                                                                E("count", f"len({name})", line=line), line=line)))
            if self.at(","):
                self.next()
                if self.peek() is not None and self.peek().kind == "id":
                    continue
            break
        if not in_for and self.at(";"):
            self.next()
        if not in_for and self.at(":"):  # not a declaration after all (label / range-for)
            self.i = start
            return None
        return out

    def brace_list(self):
        line = self.line()
        close = self.match_close(self.i)
        items = []
        for g in self.split_groups(self.i + 1, close):
            save = self.i
            self.i = self.toks.index(g[0])
            try:
                items.append(self.expr())
            except ParseFail:
                items.append(unknown("원소", line))
            self.i = save
        self.i = close + 1
        return E("list", items, line=line)

    def expr_list(self):
        out = [self.expr()]
        while self.at(","):
            self.next()
            out.append(self.expr())
        return out

    def expr_or_unknown(self):
        a = self.i
        line = self.line()
        try:
            e = self.expr()
            if self.peek() is not None and not (self.at(";") or self.at(",") or self.at(")") or self.at("}")
                                                 or self.at(":") or self.peek().line != self.toks[self.i - 1].line):
                raise ParseFail("trailing")
            return e
        except ParseFail:
            self.i = a
            s, b = self.skip_statement()
            if self.i > 0 and self.toks[self.i - 1].text == ";":
                self.i -= 1
            return unknown(self.span_text(s, b - 1), line)

    # ---- expressions (precedence climbing) ----
    def expr(self, no_struct=False):
        self.no_struct = no_struct
        return self.assignment()

    def assignment(self):
        left = self.ternary()
        t = self.peek()
        if t is not None and t.text in ASSIGN_OPS:
            line = t.line
            self.next()
            right = self.assignment()
            if t.text != "=":
                op = t.text[:-1]
                right = E("bin", op, left, right, line=line) if op in PREC and op in ("+", "-", "*", "/", "%") \
                    else unknown(f"{t.text}", line)
            return self.assign_to(left, right, line)
        return left

    def assign_to(self, target, value, line):
        if target.op == "var":
            return E("assign", target.args[0], value, line=line)
        if target.op == "index" and target.args[0]:
            return E("store", target.args[0], target.args[1], value, line=line)
        if target.op == "un" and target.args[0] == "*" and target.args[1].op == "var":
            return E("assign", target.args[1].args[0], value, "deref", line=line)  # *x = v through &mut / a pointer
        return E("seq", [value, E("havocexpr", target, line=line)], line=line)

    def ternary(self):
        cond = self.range_expr()
        if self.at("?") and not self.rust:
            line = self.line()
            self.next()
            a = self.assignment()
            self.expect(":")
            b = self.assignment()
            return E("ite", cond, a, b, line=line)
        return cond

    def range_expr(self):
        if self.rust and (self.at("..") or self.at("..=")):
            inclusive = self.next().text == "..="
            hi = self.binary(1)
            return E("range", E("num", 0), hi, inclusive, line=self.line())
        left = self.binary(1)
        if self.rust and (self.at("..") or self.at("..=")):
            line = self.line()
            inclusive = self.next().text == "..="
            if self.peek() is None or self.at("{") or self.at(")") or self.at("]"):
                return E("range", left, unknown("끝 없는 범위", line), inclusive, line=line)
            right = self.binary(1)
            return E("range", left, right, inclusive, line=line)
        return left

    def binary(self, min_prec):
        left = self.unary()
        while True:
            t = self.peek()
            if t is None:
                return left
            op = t.text
            if op == "as" and self.rust:
                self.next()
                ty = self.next().text
                left = E("builtin", "float", [left], line=t.line) if ty in ("f32", "f64") else left
                continue
            if op == "instanceof":
                self.next()
                self.next()
                left = unknown("instanceof", t.line)
                continue
            prec = PREC.get(op)
            if prec is None or prec < min_prec:
                return left
            self.next()
            right = self.binary(prec + 1)
            op = {"===": "==", "!==": "!=", "&&": "and", "||": "or"}.get(op, op)
            if op in ("|", "^", "&", "<<", ">>"):
                left = E("bitop", op, left, right, line=t.line)
            else:
                left = E("bin", op, left, right, line=t.line)

    def unary(self):
        t = self.peek()
        if t is None:
            raise ParseFail("식이 필요합니다")
        line = t.line
        if t.text == "!":
            self.next()
            return E("un", "not", self.unary(), line=line)
        if t.text == "-":
            self.next()
            return E("un", "-", self.unary(), line=line)
        if t.text == "+":
            self.next()
            return self.unary()
        if t.text == "~":
            self.next()
            self.unary()
            return unknown("~", line)
        if t.text in ("++", "--"):
            self.next()
            target = self.unary()
            if target.op == "var":
                return E("inc", target.args[0], 1 if t.text == "++" else -1, True, line=line)
            return unknown(t.text, line)
        if t.text == "&":
            self.next()
            if self.at("mut"):
                self.next()
            return E("addr", self.unary(), line=line)
        if t.text == "&&":
            self.next()
            return E("addr", E("addr", self.unary(), line=line), line=line)
        if t.text == "*":
            self.next()
            inner = self.unary()
            return E("un", "*", inner, line=line) if inner.op == "var" else unknown("*", line)
        if t.text == "(" and not self.rust:
            # C/Java cast: (int) x
            k = self.i + 1
            words = []
            while k < len(self.toks) and self.toks[k].text != ")":
                words.append(self.toks[k].text)
                k += 1
            if words and all(w in TYPE_WORDS or INT_TYPES.match(w) or w in REAL_TYPES or w in ("*", "&")
                             for w in words) and k + 1 < len(self.toks) \
                    and self.toks[k + 1].text not in (")", ";", ",", "+", "-", "*", "/", "<", ">", "=", "&&", "||"):
                self.i = k + 1
                inner = self.unary()
                if any(w in REAL_TYPES for w in words):
                    return E("builtin", "float", [inner], line=line)
                if any(INT_TYPES.match(w) for w in words):
                    return E("builtin", "int", [inner], line=line)
                return inner
        return self.postfix(self.primary())

    def primary(self):
        t = self.next()
        line = t.line
        x = t.text
        if t.kind == "num":
            value, is_real = parse_number(x)
            return E("real" if is_real else "num", value, line=line)
        if t.kind == "chr":
            body = x[1:-1]
            if body.startswith("\\"):
                return E("num", {"n": 10, "t": 9, "0": 0, "\\": 92, "'": 39, "r": 13}.get(body[1:2], 0), line=line)
            return E("num", ord(body), line=line)
        if t.kind == "str":
            return E("str", x[1:-1], line=line)
        if x in ("true", "false"):
            return E("bool", x == "true", line=line)
        if x in ("null", "nullptr", "NULL", "None", "undefined"):
            return unknown(x, line)
        if x == "(":
            if self.at(")"):
                self.next()
                return unknown("()", line)
            saved = getattr(self, "no_struct", False)
            self.no_struct = False
            e = self.assignment()
            if self.at(","):
                items = [e]
                while self.at(","):
                    self.next()
                    if self.at(")"):
                        break
                    items.append(self.assignment())
                e = E("list", items, line=line)
            self.no_struct = saved
            self.expect(")")
            return e
        if x == "[":
            close = self.match_close(self.i - 1)
            self.i -= 1
            items = []
            for g in self.split_groups(self.i + 1, close):
                save = self.i
                self.i = self.toks.index(g[0])
                try:
                    items.append(self.expr())
                except ParseFail:
                    items.append(unknown("원소", line))
                self.i = save
            self.i = close + 1
            if len(items) == 1 and items[0].op == "list":
                pass
            return E("list", items, line=line)
        if x == "new":
            return self.new_expr(line)
        if x == "{" or x in ("if", "match", "loop", "function", "unsafe", "move") or x == "|" or x == "||":
            # block expressions, closures, allocations: unknown value
            self.i -= 1
            s, b = self.skip_expr_tokens()
            return unknown(self.span_text(s, b - 1), line)
        if t.kind == "id":
            if self.rust and self.at("!"):  # vec![...] and other macros
                self.next()
                if self.at("[") or self.at("(") or self.at("{"):
                    open_i = self.i
                    close = self.match_close(open_i)
                    if x == "vec" and self.toks[open_i].text == "[":
                        texts = [tk.text for tk in self.toks[open_i + 1:close]]
                        if ";" in texts:
                            semi = open_i + 1 + texts.index(";")
                            save = self.i
                            self.i = open_i + 1
                            try:
                                fill = self.expr()
                                self.i = semi + 1
                                count = self.expr()
                                self.i = close + 1
                                return E("fill", fill, count, line=line)
                            except ParseFail:
                                self.i = save
                        return self._list_from(open_i, close, line)
                    self.i = close + 1
                return unknown(f"{x}!", line)
            name = x
            while self.at("::") and self.peek(1) is not None and self.peek(1).kind == "id":
                self.next()
                name += "::" + self.next().text
            if self.at("::") and self.at("<", 1):  # turbofish
                self.next()
                self.i = self.skip_angles(self.i)
            if self.no_struct is False and self.at("{") and name[:1].isupper() and self.rust:
                self.i = self.match_close(self.i) + 1
                return unknown(name + " {…}", line)
            return E("var", name, line=line)
        raise ParseFail(f"{line}행: 예상하지 못한 '{x}'")

    def new_expr(self, line):
        type_start = self.i
        while self.peek() is not None and (self.peek().kind == "id" or self.at("::") or self.at(".")):
            self.next()
        type_text = self.span_text(type_start, self.i - 1)
        if self.at("<"):
            self.i = self.skip_angles(self.i)
        if self.at("["):
            close = self.match_close(self.i)
            size = None
            if close > self.i + 1:
                self.next()
                try:
                    size = self.expr()
                except ParseFail:
                    size = None
            self.i = close + 1
            while self.at("["):
                self.i = self.match_close(self.i) + 1
            if self.at("{"):
                return self.brace_list()
            if size is not None:
                zero = E("bool", False) if type_text in BOOL_TYPES else \
                    E("real", 0.0) if type_text in REAL_TYPES else E("num", 0)
                return E("fill", zero, size, line=line)
            return unknown(f"new {type_text}[]", line)
        if self.at("("):
            close = self.match_close(self.i)
            empty = close == self.i + 1
            self.i = close + 1
            if self.at("{"):  # anonymous class
                self.i = self.match_close(self.i) + 1
                return unknown(f"new {type_text}", line)
            if empty and ARRAY_TYPES.search(type_text):
                return E("list", [], line=line)
        return unknown(f"new {type_text}", line)

    def _list_from(self, open_i, close, line):
        items = []
        for g in self.split_groups(open_i + 1, close):
            save = self.i
            self.i = self.toks.index(g[0])
            try:
                items.append(self.expr())
            except ParseFail:
                items.append(unknown("원소", line))
            self.i = save
        self.i = close + 1
        return E("list", items, line=line)

    def skip_expr_tokens(self):
        start = self.i
        while self.peek() is not None:
            t = self.peek().text
            if t in ("(", "[", "{"):
                self.i = self.match_close(self.i) + 1
                if t == "{" and (self.at(";") or self.at(")") or self.at(",") or self.at("}")):
                    break
                if t == "{" and not self.at("else"):
                    break
                continue
            if t in (";", ")", "]", "}", ","):
                break
            self.i += 1
        return start, self.i

    def call_args(self):
        open_i = self.i
        close = self.match_close(open_i)
        args = []
        for g in self.split_groups(open_i + 1, close):
            save = self.i
            self.i = self.toks.index(g[0])
            try:
                saved = getattr(self, "no_struct", False)
                self.no_struct = False
                args.append(self.assignment())
                self.no_struct = saved
            except ParseFail:
                args.append(unknown("인자", g[0].line))
            self.i = save
        self.i = close + 1
        return args

    def postfix(self, e):
        while True:
            t = self.peek()
            if t is None:
                return e
            line = t.line
            if t.text == "(":
                args = self.call_args()
                e = self.make_call(e, args, line)
                continue
            if t.text == "[":
                self.next()
                idx = self.expr()
                self.expect("]")
                e = E("index", e.args[0], idx, line=line) if e.op == "var" else unknown("[]", line)
                continue
            if t.text in (".", "->") or (t.text == "?" and self.rust):
                self.next()
                if t.text == "?":
                    continue
                if self.peek() is not None and self.peek().kind == "num":  # tuple field
                    self.next()
                    e = unknown("tuple field", line)
                    continue
                member = self.next().text
                if self.at("::") and self.at("<", 1):
                    self.next()
                    self.i = self.skip_angles(self.i)
                if self.at("("):
                    args = self.call_args()
                    e = self.make_method(e, member, args, line)
                elif member == "length" and e.op == "var":
                    e = E("len", e, line=line)
                elif e.op == "var":
                    e = E("var", f"{e.args[0]}.{member}", line=line)
                else:
                    e = unknown(f".{member}", line)
                continue
            if t.text in ("++", "--") and e.op == "var":
                self.next()
                e = E("inc", e.args[0], 1 if t.text == "++" else -1, False, line=line)
                continue
            return e

    def make_call(self, f, args, line):
        name = f.args[0] if f.op == "var" else "…"
        short = name.split("::")[-1].split(".")[-1]
        if name in EXIT_CALLS:
            return E("abort", line=line)
        if short in ("abs", "llabs", "labs", "fabs") and len(args) == 1:
            return E("builtin", "abs", args, line=line)
        if short in ("max", "min", "fmax", "fmin") and len(args) >= 2:
            return E("builtin", short.lstrip("f"), args, line=line)
        if name == "assert" and args:
            return E("assertexpr", args[0], line=line)
        if name in ("strlen", "len") and len(args) == 1:
            return E("len", args[0], line=line)
        mutated = []
        for a in args:
            if a.op == "addr" and a.args[0].op == "var":
                mutated.append(a.args[0].args[0])
            elif a.op == "var" and not self.rust:
                mutated.append(a.args[0])  # arrays/objects passed by reference
        return E("call", name, None, args, mutated, line=line)

    def make_method(self, recv, member, args, line):
        if member in LEN_METHODS and not args and recv.op in ("var", "addr"):
            return E("len", recv if recv.op == "var" else recv.args[0], line=line)
        if member in ("abs",) and not args:
            return E("builtin", "abs", [recv], line=line)
        if member in ("max", "min") and len(args) == 1:
            return E("builtin", member, [recv, args[0]], line=line)
        if member in ("is_empty", "isEmpty", "empty") and not args and recv.op == "var":
            return E("bin", "==", E("len", recv, line=line), E("num", 0), line=line)
        if member in ("get",) and len(args) == 1 and recv.op == "var" and not self.rust:
            return E("index", recv.args[0], args[0], line=line)
        if recv.op == "var" and member in MUT_METHODS:
            return E("method", recv.args[0], MUT_METHODS[member], args, line=line)
        if member in ("iter", "iter_mut", "into_iter", "enumerate", "rev", "step_by", "chars", "bytes", "clone",
                      "to_vec", "to_owned", "unwrap", "as_slice", "as_ref", "borrow", "copied", "cloned"):
            if member in ("clone", "to_vec", "to_owned", "unwrap", "as_slice", "as_ref", "borrow", "copied", "cloned"):
                return recv
            return E("method", recv, member, args, line=line)
        owner = recv.args[0] if recv.op == "var" else None
        mutated = [a.args[0].args[0] for a in args if a.op == "addr" and a.args[0].op == "var"]
        return E("call", f"{expr_text(recv) if recv.op == 'var' else '…'}.{member}", owner, args, mutated, line=line)


# --------------------------------------------------------------------------------------------
# Symbolic engine
# --------------------------------------------------------------------------------------------

class SymArray:
    __slots__ = ("arr", "length", "elem")

    def __init__(self, arr, length, elem):
        self.arr, self.length, self.elem = arr, length, elem


class State:
    __slots__ = ("pc", "env")

    def __init__(self, pc, env):
        self.pc, self.env = pc, env

    def copy(self, pc=None):
        return State(self.pc if pc is None else pc, dict(self.env))


class Frame:
    def __init__(self):
        self.breaks = []
        self.continues = []
        self.leaves = []   # return / raise states while this loop was running


class Engine:
    def __init__(self, language, deadline):
        self.lang = language
        self.ctx = z3.Context()
        self.deadline = deadline
        self.checks = 0
        self.timeouts = 0
        self.steps = 0
        self.fresh_n = 0
        self.recording = True
        self.approx = False
        self.depth = 0
        self.frames = []
        self.TRUE = z3.BoolVal(True, self.ctx)
        self.FALSE = z3.BoolVal(False, self.ctx)
        self.Int = z3.IntSort(self.ctx)
        self.Real = z3.RealSort(self.ctx)
        self.Bool = z3.BoolSort(self.ctx)
        self.small = []

    # ---- solver ----
    def check(self, formula, want_model=True):
        if time.monotonic() > self.deadline:
            self.timeouts += 1
            return "unknown", None
        if z3.is_false(formula):
            return "unsat", None
        solver = z3.Solver(ctx=self.ctx)
        remaining = max(50, int((self.deadline - time.monotonic()) * 1000))
        solver.set("timeout", min(CHECK_TIMEOUT_MS, remaining))
        solver.add(formula)
        self.checks += 1
        res = solver.check()
        if res == z3.sat:
            if not want_model:
                return "sat", None
            model = solver.model()
            # Prefer a witness with small numbers: re-solve inside a tight box, then a wider one.
            for box in self.small:
                solver.push()
                solver.add(box)
                found = solver.check() == z3.sat
                if found:
                    model = solver.model()
                solver.pop()
                if found:
                    break
            return "sat", model
        if res == z3.unsat:
            return "unsat", None
        self.timeouts += 1
        return "unknown", None

    def tick(self):
        self.steps += 1
        if self.steps > MAX_STEPS:
            raise Budget()

    # ---- values ----
    def sort_of(self, kind):
        return {"int": self.Int, "real": self.Real, "bool": self.Bool}.get(kind, self.Int)

    def fresh(self, label, sort=None):
        self.fresh_n += 1
        sym = z3.Const(f"{label}#{self.fresh_n}", sort if sort is not None else self.Int)
        self.sources.append({"label": label, "sym": sym})
        return sym

    def num(self, v):
        if isinstance(v, SymArray):
            return v.length
        if z3.is_bool(v):
            return z3.If(v, z3.IntVal(1, self.ctx), z3.IntVal(0, self.ctx))
        return v

    def unify(self, a, b):
        a, b = self.num(a), self.num(b)
        if z3.is_real(a) and z3.is_int(b):
            b = z3.ToReal(b)
        elif z3.is_int(a) and z3.is_real(b):
            a = z3.ToReal(a)
        return a, b

    def truth(self, v):
        if isinstance(v, SymArray):
            return v.length != 0
        if z3.is_bool(v):
            return v
        if z3.is_array(v):
            return self.TRUE
        return v != (z3.RealVal(0, self.ctx) if z3.is_real(v) else z3.IntVal(0, self.ctx))

    def same(self, a, b):
        if isinstance(a, SymArray) and isinstance(b, SymArray):
            return a.arr.eq(b.arr) and a.length.eq(b.length)
        if isinstance(a, SymArray) or isinstance(b, SymArray):
            return False
        return a.eq(b)

    def ite(self, c, a, b):
        if isinstance(a, SymArray) or isinstance(b, SymArray):
            if not (isinstance(a, SymArray) and isinstance(b, SymArray)) or a.arr.sort() != b.arr.sort():
                return a if isinstance(a, SymArray) else b
            return SymArray(z3.If(c, a.arr, b.arr), z3.If(c, a.length, b.length), a.elem)
        if a.sort() != b.sort():
            if z3.is_bool(a) or z3.is_bool(b):
                a, b = self.num(a), self.num(b)
            if a.sort() != b.sort():
                a, b = self.unify(a, b)
        return z3.If(c, a, b)

    def equal(self, a, b):
        if isinstance(a, SymArray) and isinstance(b, SymArray):
            if a.arr.sort() != b.arr.sort():
                return self.FALSE
            return z3.And(a.length == b.length, a.arr == b.arr)
        if isinstance(a, SymArray) or isinstance(b, SymArray):
            return self.FALSE
        if a.sort() != b.sort():
            a, b = self.unify(a, b)
        return a == b

    def merge(self, states):
        states = [s for s in states if s is not None and not z3.is_false(s.pc)]
        if not states:
            return None
        if len(states) == 1:
            return states[0]
        pc = z3.Or(*[s.pc for s in states])
        env = {}
        keys = set()
        for s in states:
            keys.update(s.env)
        for key in keys:
            vals = [(s.pc, s.env.get(key)) for s in states]
            present = [v for _, v in vals if v is not None]
            base = present[-1]
            if all(self.same(v, base) for v in present):
                env[key] = base
                continue
            out = vals[-1][1] if vals[-1][1] is not None else base
            for c, v in reversed(vals[:-1]):
                if v is None or self.same(v, out):
                    continue
                out = self.ite(c, v, out)
            env[key] = out
        return State(pc, env)

    # ---- inputs & witnesses ----
    def setup(self, fn):
        self.sources = []
        env = {}
        pcs = []
        self.inputs = []
        for p in fn["params"]:
            name = p["name"]
            if p["sort"] == "array":
                elem = self.sort_of(p["elem"])
                arr = z3.Array(name, self.Int, elem)
                length = z3.Int(f"len({name})", self.ctx)
                pcs.append(length >= 0)
                env[name] = SymArray(arr, length, elem)
                self.inputs.append({"param": p, "array": env[name]})
            elif p["sort"] in ("int", "real", "bool"):
                sym = z3.Const(name, self.sort_of(p["sort"]))
                if p.get("nonneg"):
                    pcs.append(sym >= 0)
                env[name] = sym
                self.inputs.append({"param": p, "sym": sym})
            else:
                self.inputs.append({"param": p, "opaque": True})
        pc = z3.And(*pcs) if pcs else self.TRUE
        self.small = []
        for scalar, length, element in ((50, 6, 20), (1000, 64, 100)):
            box = []
            for inp in self.inputs:
                if "sym" in inp and not z3.is_bool(inp["sym"]):
                    box += [inp["sym"] >= -scalar, inp["sym"] <= scalar]
                elif "array" in inp:
                    arr = inp["array"]
                    box.append(arr.length <= length)
                    if not z3.is_bool(z3.Select(arr.arr, z3.IntVal(0, self.ctx))):
                        for k in range(MAX_WITNESS_ELEMENTS):
                            x = z3.Select(arr.arr, z3.IntVal(k, self.ctx))
                            box += [x >= -element, x <= element]
            if box:
                self.small.append(z3.And(*box))
        return State(pc, env)

    def witness(self, model):
        if model is None:
            return None
        params = []
        for inp in self.inputs:
            p = inp["param"]
            if inp.get("opaque"):
                continue
            if "array" in inp:
                length = model.eval(inp["array"].length, model_completion=True).as_long()
                shown = max(0, min(length, MAX_WITNESS_ELEMENTS))
                items = [self.model_value(model.eval(z3.Select(inp["array"].arr, z3.IntVal(k, self.ctx)),
                                                     model_completion=True)) for k in range(shown)]
                params.append({"name": p["name"], "value": self.literal_list(items, p, length),
                               "length": length})
            else:
                params.append({"name": p["name"], "value": self.literal(self.model_value(
                    model.eval(inp["sym"], model_completion=True)))})
        others = []
        decls = {d.name() for d in model.decls()}
        for src in self.sources:
            name = str(src["sym"])
            if name in decls and len(others) < 6:
                val = self.model_value(model.eval(src["sym"], model_completion=True))
                others.append({"label": src["label"], "value": self.literal(val)})
        return {"params": params, "others": others}

    @staticmethod
    def model_value(v):
        if z3.is_true(v):
            return True
        if z3.is_false(v):
            return False
        if z3.is_int_value(v):
            return v.as_long()
        if z3.is_rational_value(v):
            return Fraction(v.numerator_as_long(), v.denominator_as_long())
        if z3.is_algebraic_value(v):
            return float(v.approx(6).as_decimal(6).rstrip("?"))
        return str(v)

    def literal(self, v):
        if isinstance(v, bool):
            return ("True" if v else "False") if self.lang == "python" else ("true" if v else "false")
        if isinstance(v, Fraction):
            if v.denominator == 1:
                return f"{v.numerator}.0"
            return repr(round(float(v), 6))
        if isinstance(v, float):
            return repr(v)
        return str(v)

    def literal_list(self, items, p, length):
        if p.get("string"):
            chars = "".join(chr(x) if isinstance(x, int) and 32 <= x < 127 and chr(x) not in "\"\\" else "a"
                            for x in items)
            if length > len(items):
                chars += "a" * min(length - len(items), 64)
            text = f'"{chars}"'
            return text + (".to_string()" if self.lang == "rust" and "String" in p.get("type", "") else "")
        parts = [self.literal(x) for x in items]
        if length > len(items):
            parts.append(f"… 총 {length}개")
        body = ", ".join(parts)
        if self.lang == "python":
            return f"[{body}]"
        if self.lang == "rust":
            ty = p.get("type", "")
            if ty.startswith("&mut"):
                return f"&mut vec![{body}]"
            if ty.startswith("&") and "Vec" not in ty:
                return f"&[{body}]"
            return f"vec![{body}]" if "Vec" in ty or not ty.startswith("&") else f"&vec![{body}]"
        if self.lang == "java":
            elem = {"real": "double", "bool": "boolean"}.get(p.get("elem"), "int")
            return f"new {elem}[]{{{body}}}" if "[" in p.get("type", "") else f"List.of({body})"
        if self.lang == "javascript":
            return f"[{body}]"
        return f"{{{body}}}"

    # ---- expressions ----
    def lookup(self, st, name, line):
        v = st.env.get(name)
        if v is None:
            v = self.fresh(name if "." in name or name[:1] != "§" else name)
            st.env[name] = v
        return v

    def ev(self, e, st, guard=None):
        self.tick()
        op, a = e.op, e.args
        if op == "num":
            return z3.IntVal(a[0], self.ctx)
        if op == "real":
            return z3.RealVal(a[0], self.ctx)
        if op == "bool":
            return z3.BoolVal(a[0], self.ctx)
        if op == "str":
            n = len(a[0])
            return SymArray(z3.K(self.Int, z3.IntVal(0, self.ctx)), z3.IntVal(n, self.ctx), self.Int) \
                if n != 1 else z3.IntVal(ord(a[0]), self.ctx)
        if op == "var":
            return self.lookup(st, a[0], e.line)
        if op == "unknown":
            self.approx = True
            return self.fresh(f"{a[0]} ({e.line}행)" if e.line else a[0])
        if op == "count":
            v = self.fresh(a[0])
            st.pc = z3.And(st.pc, v >= 0)
            self.approx = True
            return v
        if op == "len":
            target = a[0]
            v = self.ev(target, st, guard)
            if isinstance(v, SymArray):
                return v.length
            label = f"len({expr_text(target)})"
            key = f"§len:{expr_text(target)}"
            if key not in st.env:
                sym = self.fresh(label)
                st.pc = z3.And(st.pc, sym >= 0)
                st.env[key] = sym
            return st.env[key]
        if op == "un":
            if a[0] == "not":
                return z3.Not(self.truth(self.ev(a[1], st, guard)))
            if a[0] == "*":
                return self.ev(a[1], st, guard)
            v = self.num(self.ev(a[1], st, guard))
            return -v
        if op == "bin":
            return self.binop(e, st, guard)
        if op == "bitop":
            self.ev(a[1], st, guard)
            self.ev(a[2], st, guard)
            self.approx = True
            return self.fresh(f"비트 연산 ({e.line}행)")
        if op == "ite":
            c = self.truth(self.ev(a[0], st, guard))
            before = dict(st.env)
            x = self.ev(a[1], st, (guard or []) + [c])
            after_x = st.env
            st.env = dict(before)
            y = self.ev(a[2], st, (guard or []) + [z3.Not(c)])
            after_y = st.env
            st.env = self.merge_env(c, after_x, after_y)
            return self.ite(c, x, y)
        if op == "index":
            return self.index(e, st, guard)
        if op == "builtin":
            return self.builtin(e, st, guard)
        if op == "list":
            items = [self.ev(x, st, guard) for x in a[0]]
            scalars = [x for x in items if not isinstance(x, SymArray)]
            elem = scalars[0].sort() if scalars else self.Int
            arr = z3.K(self.Int, z3.IntVal(0, self.ctx) if elem == self.Int else
                       z3.RealVal(0, self.ctx) if elem == self.Real else z3.BoolVal(False, self.ctx))
            for k, x in enumerate(items):
                if isinstance(x, SymArray):
                    x = self.fresh("원소", elem)
                if x.sort() != elem:
                    x = self.unify(x, z3.Const("§", elem))[0] if elem != self.Bool else self.truth(x)
                    if x.sort() != elem:
                        x = self.fresh("원소", elem)
                arr = z3.Store(arr, z3.IntVal(k, self.ctx), x)
            return SymArray(arr, z3.IntVal(len(items), self.ctx), elem)
        if op == "fill":
            v = self.ev(a[0], st, guard)
            n = self.num(self.ev(a[1], st, guard))
            if isinstance(v, SymArray):
                v = self.fresh("원소")
            if z3.is_real(n):
                n = z3.ToInt(n)
            return SymArray(z3.K(self.Int, v), z3.If(n > 0, n, z3.IntVal(0, self.ctx)), v.sort())
        if op == "assign":
            v = self.ev(a[1], st, guard)
            st.env[a[0]] = v
            return v
        if op == "store":
            self.store(e, st, guard)
            return z3.IntVal(0, self.ctx)
        if op == "inc":
            name, delta, prefix = a
            old = self.num(self.lookup(st, name, e.line))
            new = old + (z3.RealVal(delta, self.ctx) if z3.is_real(old) else z3.IntVal(delta, self.ctx))
            st.env[name] = new
            return new if prefix else old
        if op == "method":
            return self.method(e, st, guard)
        if op == "call":
            name, owner, args, mutated = a
            for x in args:
                self.ev(x, st, guard)
            for m in list(mutated) + ([owner] if owner else []):
                if m in st.env:
                    self.havoc_name(st, m, keep_length=True)
            self.approx = True
            return self.fresh(f"{name}(…) ({e.line}행)")
        if op == "addr":
            return self.ev(a[0], st, guard)
        if op == "range":
            self.approx = True
            return self.fresh("범위")
        if op == "seq":
            out = None
            for x in a[0]:
                out = self.ev(x, st, guard)
            return out
        if op == "havocexpr":
            self.approx = True
            return z3.IntVal(0, self.ctx)
        if op == "abort":
            st.pc = self.FALSE
            return z3.IntVal(0, self.ctx)
        if op == "assertexpr":
            c = self.truth(self.ev(a[0], st, guard))
            self.warn_assert(e.line, st, c, guard, "assert")
            st.pc = z3.And(st.pc, c)
            return z3.IntVal(0, self.ctx)
        self.approx = True
        return self.fresh("?")

    def merge_env(self, c, env_a, env_b):
        out = {}
        for k in set(env_a) | set(env_b):
            x, y = env_a.get(k), env_b.get(k)
            if x is None or y is None:
                out[k] = x if y is None else y
            elif self.same(x, y):
                out[k] = x
            else:
                out[k] = self.ite(c, x, y)
        return out

    def guarded(self, st, guard, extra):
        parts = [st.pc] + list(guard or []) + [extra]
        return z3.And(*parts)

    def binop(self, e, st, guard):
        op, l, r = e.args
        if op in ("and", "or"):
            x = self.truth(self.ev(l, st, guard))
            before = dict(st.env)
            g = x if op == "and" else z3.Not(x)
            y = self.truth(self.ev(r, st, (guard or []) + [g]))
            if st.env != before:
                after = st.env
                st.env = self.merge_env(g, after, before)
            return z3.And(x, y) if op == "and" else z3.Or(x, y)
        x = self.ev(l, st, guard)
        y = self.ev(r, st, guard)
        if op in COMPARISONS:
            if op in ("==", "!="):
                eq = self.equal(x, y) if (z3.is_bool(x) if not isinstance(x, SymArray) else False) == \
                    (z3.is_bool(y) if not isinstance(y, SymArray) else False) else self.equal(*self.unify(x, y))
                return eq if op == "==" else z3.Not(eq)
            x, y = self.unify(x, y)
            return {"<": x < y, "<=": x <= y, ">": x > y, ">=": x >= y}[op]
        if isinstance(x, SymArray) or isinstance(y, SymArray):
            if op == "+" and isinstance(x, SymArray) and isinstance(y, SymArray):
                self.approx = True
                arr = z3.Array(f"concat#{self.fresh_n}", self.Int, x.elem)
                self.fresh_n += 1
                return SymArray(arr, x.length + y.length, x.elem)
            self.approx = True
            return self.fresh(f"식 ({e.line}행)")
        x, y = self.unify(x, y)
        if op == "+":
            return x + y
        if op == "-":
            return x - y
        if op == "*":
            return x * y
        if op == "**":
            if r.op == "num" and 0 <= r.args[0] <= 8:
                out = z3.IntVal(1, self.ctx) if z3.is_int(x) else z3.RealVal(1, self.ctx)
                for _ in range(r.args[0]):
                    out = out * x
                return out
            self.approx = True
            return self.fresh(f"거듭제곱 ({e.line}행)", x.sort())
        if op in ("/", "//", "%"):
            self.warn_div0(e.line, st, guard, y)
            real_div = op == "/" and (self.lang in ("python", "javascript") or z3.is_real(x))
            if real_div:
                xr = z3.ToReal(x) if z3.is_int(x) else x
                yr = z3.ToReal(y) if z3.is_int(y) else y
                return xr / yr
            if z3.is_real(x):
                self.approx = True
                return self.fresh(f"실수 나머지 ({e.line}행)", self.Real)
            floor = self.lang == "python"
            q = self.floor_div(x, y) if floor else self.trunc_div(x, y)
            return q if op != "%" else x - y * q
        self.approx = True
        return self.fresh(f"연산 {op}")

    @staticmethod
    def const_int(b):
        b = z3.simplify(b)
        return b.as_long() if z3.is_int_value(b) else None

    def floor_div(self, a, b):
        # Z3's integer division is Euclidean; equal to floor division when the divisor is positive.
        k = self.const_int(b)
        if k is not None and k != 0:
            kv = z3.IntVal(abs(k), self.ctx)
            return a / kv if k > 0 else (-a) / kv
        return z3.If(b > 0, a / b, (-a) / (-b))

    def trunc_div(self, a, b):
        k = self.const_int(b)
        absa = z3.If(a >= 0, a, -a)
        if k is not None and k != 0:
            q = absa / z3.IntVal(abs(k), self.ctx)
            return z3.If(a >= 0, q, -q) if k > 0 else z3.If(a >= 0, -q, q)
        absb = z3.If(b >= 0, b, -b)
        q = absa / absb
        return z3.If((a >= 0) == (b >= 0), q, -q)

    def builtin(self, e, st, guard):
        name, args = e.args
        vals = [self.ev(x, st, guard) for x in args]
        if name == "abs" and vals and not isinstance(vals[0], SymArray):
            v = self.num(vals[0])
            return z3.If(v >= 0, v, -v)
        if name in ("min", "max") and len(vals) >= 2 and not any(isinstance(v, SymArray) for v in vals):
            out = self.num(vals[0])
            for v in vals[1:]:
                out, v = self.unify(out, v)
                out = z3.If(v < out, v, out) if name == "min" else z3.If(v > out, v, out)
            return out
        if name in ("int",) and vals and not isinstance(vals[0], SymArray):
            v = self.num(vals[0])
            if z3.is_real(v):
                return z3.If(v >= 0, z3.ToInt(v), -z3.ToInt(-v))
            return v
        if name == "float" and vals and not isinstance(vals[0], SymArray):
            v = self.num(vals[0])
            return z3.ToReal(v) if z3.is_int(v) else v
        if name == "bool" and vals:
            return self.truth(vals[0])
        if name in ("floor", "ceil") and vals and not isinstance(vals[0], SymArray):
            v = self.num(vals[0])
            if z3.is_int(v):
                return v
            return z3.ToInt(v) if name == "floor" else -z3.ToInt(-v)
        self.approx = True
        return self.fresh(f"{name}(…) ({e.line}행)")

    def array_of(self, st, name, line):
        v = st.env.get(name)
        if isinstance(v, SymArray):
            return v
        if v is None or name.startswith("§") is False:
            arr = z3.Const(f"{name}[]#{self.fresh_n}", z3.ArraySort(self.Int, self.Int))
            self.fresh_n += 1
            length = self.fresh(f"len({name})")
            st.pc = z3.And(st.pc, length >= 0)
            v = SymArray(arr, length, self.Int)
            st.env[name] = v
            self.approx = True
            return v
        return None

    def norm_index(self, arr, idx):
        idx = self.num(idx)
        if z3.is_real(idx):
            idx = z3.ToInt(idx)
        if self.lang == "python":
            return z3.If(idx < 0, idx + arr.length, idx)
        return idx

    def index(self, e, st, guard):
        name, idx_e = e.args
        if name is None:
            self.approx = True
            return self.fresh("인덱스")
        arr = self.array_of(st, name, e.line)
        idx = self.ev(idx_e, st, guard)
        if isinstance(idx, SymArray):
            self.approx = True
            return self.fresh("인덱스")
        raw = self.num(idx)
        if z3.is_real(raw):
            raw = z3.ToInt(raw)
        self.warn_index(e.line, st, guard, arr, raw, name)
        return z3.Select(arr.arr, self.norm_index(arr, raw))

    def store(self, e, st, guard):
        name, idx_e, val_e = e.args
        arr = self.array_of(st, name, e.line)
        idx = self.ev(idx_e, st, guard)
        val = self.ev(val_e, st, guard)
        if isinstance(idx, SymArray) or isinstance(val, SymArray):
            self.havoc_name(st, name, keep_length=True)
            return
        raw = self.num(idx)
        if z3.is_real(raw):
            raw = z3.ToInt(raw)
        self.warn_index(e.line, st, guard, arr, raw, name)
        val = self.coerce(val, arr.elem)
        st.env[name] = SymArray(z3.Store(arr.arr, self.norm_index(arr, raw), val), arr.length, arr.elem)

    def coerce(self, v, sort):
        if v.sort() == sort:
            return v
        if sort == self.Bool:
            return self.truth(v)
        v = self.num(v)
        if sort == self.Real and z3.is_int(v):
            return z3.ToReal(v)
        if sort == self.Int and z3.is_real(v):
            return z3.ToInt(v)
        return v

    def method(self, e, st, guard):
        recv, kind, args = e.args
        if not isinstance(recv, str):
            self.approx = True
            for x in args:
                self.ev(x, st, guard)
            return self.fresh(f"{kind}(…)")
        vals = [self.ev(x, st, guard) for x in args]
        arr = self.array_of(st, recv, e.line)
        if arr is None:
            return self.fresh("?")
        if kind == "push" and len(vals) == 1 and not isinstance(vals[0], SymArray):
            st.env[recv] = SymArray(z3.Store(arr.arr, arr.length, self.coerce(vals[0], arr.elem)), arr.length + 1,
                                    arr.elem)
            return z3.IntVal(0, self.ctx)
        if kind == "pop" and not vals:
            self.warn_assert(e.line, st, arr.length > 0, guard, "pop")
            st.env[recv] = SymArray(arr.arr, z3.If(arr.length > 0, arr.length - 1, arr.length), arr.elem)
            return z3.Select(arr.arr, arr.length - 1)
        if kind == "clear":
            st.env[recv] = SymArray(arr.arr, z3.IntVal(0, self.ctx), arr.elem)
            return z3.IntVal(0, self.ctx)
        if kind == "shuffle":
            self.havoc_name(st, recv, keep_length=True)
            return z3.IntVal(0, self.ctx)
        if kind == "grow" or kind == "push":
            new = self.fresh(f"len({recv})")
            st.pc = z3.And(st.pc, new >= arr.length)
            st.env[recv] = SymArray(self.fresh_array(recv, arr.elem), new, arr.elem)
            self.approx = True
            return z3.IntVal(0, self.ctx)
        if kind == "shrink":
            new = self.fresh(f"len({recv})")
            st.pc = z3.And(st.pc, new >= 0, new <= arr.length)
            st.env[recv] = SymArray(self.fresh_array(recv, arr.elem), new, arr.elem)
            self.approx = True
            return z3.IntVal(0, self.ctx)
        self.approx = True
        return self.fresh(f"{recv}.{kind}(…)")

    def fresh_array(self, name, elem):
        self.fresh_n += 1
        return z3.Const(f"{name}[]#{self.fresh_n}", z3.ArraySort(self.Int, elem))

    def havoc_name(self, st, name, keep_length=False):
        v = st.env.get(name)
        if isinstance(v, SymArray):
            length = v.length if keep_length else self.fresh(f"len({name})")
            if not keep_length:
                st.pc = z3.And(st.pc, length >= 0)
            st.env[name] = SymArray(self.fresh_array(name, v.elem), length, v.elem)
        elif v is not None:
            st.env[name] = self.fresh(name.split("@")[0].lstrip("§"), v.sort())
        else:
            st.env[name] = self.fresh(name.split("@")[0].lstrip("§"))

    # ---- warnings ----
    def warn(self, kind, line, formula, message):
        if not self.recording:
            return
        key = (kind, line)
        rec = self.warnings.get(key)
        if rec is not None and rec.get("witness") is not None:
            return
        res, model = self.check(formula)
        if res == "sat":
            self.warnings[key] = {"kind": kind, "line": line, "message": message, "witness": self.witness(model)}

    def warn_div0(self, line, st, guard, divisor):
        if isinstance(divisor, SymArray):
            return
        zero = z3.RealVal(0, self.ctx) if z3.is_real(divisor) else z3.IntVal(0, self.ctx)
        self.warn("div0", line, self.guarded(st, guard, divisor == zero), "0으로 나눌 수 있습니다")

    def warn_index(self, line, st, guard, arr, idx, name):
        low = -arr.length if self.lang == "python" else z3.IntVal(0, self.ctx)
        self.warn("index", line, self.guarded(st, guard, z3.Or(idx < low, idx >= arr.length)),
                  f"{name}의 인덱스가 범위를 벗어날 수 있습니다")

    def warn_assert(self, line, st, cond, guard, kind):
        message = "빈 배열에서 pop 할 수 있습니다" if kind == "pop" else "assert가 실패할 수 있습니다"
        self.warn("assert" if kind != "pop" else "pop", line, self.guarded(st, guard, z3.Not(cond)), message)

    # ---- branches ----
    def branch_record(self, key, meta):
        rec = self.branches.get(key)
        if rec is None:
            rec = self.branches[key] = dict(meta, arrivals=0, true=False, false=False, unknown=False,
                                            trueWitness=None, falseWitness=None)
        return rec

    def decide(self, st, c, rec=None):
        """(can be true, can be false) under st.pc; records witnesses on rec."""
        if not self.recording:
            return True, True
        out = []
        for side, formula in (("true", z3.And(st.pc, c)), ("false", z3.And(st.pc, z3.Not(c)))):
            res, model = self.check(formula, want_model=rec is not None and rec.get(side + "Witness") is None)
            if rec is not None:
                if res == "sat":
                    rec[side] = True
                    if rec.get(side + "Witness") is None and model is not None:
                        rec[side + "Witness"] = self.witness(model)
                elif res == "unknown":
                    rec["unknown"] = True
            out.append(res != "unsat")
        if rec is not None:
            rec["arrivals"] += 1
        return out[0], out[1]

    # ---- statements ----
    def run_block(self, stmts, st):
        for i, s in enumerate(stmts):
            if st is None:
                self.mark_dead(stmts[i:])
                return None
            st = self.run_stmt(s, st)
        return st

    def mark_dead(self, stmts):
        """Conditions and loops after every path returned (or broke out): report them as unreachable."""
        if not self.recording:
            return
        for s in stmts:
            if not isinstance(s, dict):
                continue
            if s.get("k") == "if":
                self.branch_record(("if", s["line"], s.get("kind")), {
                    "line": s["line"], "kind": s.get("kind", "if"), "text": s.get("text", ""),
                    "thenSpan": s.get("thenSpan"), "elseSpan": s.get("elseSpan"), "elseLine": s.get("elseLine"),
                    "hasElse": bool(s["else"]) or bool(s.get("elseLine")),
                })
            elif s.get("k") == "loop":
                self.loop_record(s)
            for value in s.values():
                if isinstance(value, list) and value and isinstance(value[0], dict) and "k" in value[0]:
                    self.mark_dead(value)

    def run_stmt(self, s, st):
        self.tick()
        k = s["k"]
        if k == "assign":
            st = st.copy()
            st.env[s["name"]] = self.ev(s["expr"], st)
            return st
        if k == "expr":
            st = st.copy()
            if s["expr"] is not None:
                self.ev(s["expr"], st)
            return st
        if k == "havoc":
            st = st.copy()
            for n in s["names"]:
                self.havoc_name(st, n)
            if s.get("approx"):
                self.approx = True
            if s.get("note"):
                self.notes.add(s["note"])
            return st
        if k == "block":
            return self.run_block(s["body"], st)
        if k == "if":
            return self.run_if(s, st)
        if k == "loop":
            return self.run_loop(s, st)
        if k in ("return", "raise"):
            st = st.copy()
            if k == "return" and s.get("expr") is not None:
                self.ev(s["expr"], st)
            for f in self.frames:
                f.leaves.append(st)
            self.exits.append((k, s["line"], st))
            return None
        if k == "break":
            if self.frames:
                self.frames[-1].breaks.append(st)
            return None
        if k == "continue":
            if self.frames:
                self.frames[-1].continues.append(st)
            return None
        if k == "assert":
            st = st.copy()
            c = self.truth(self.ev(s["expr"], st))
            self.warn_assert(s["line"], st, c, None, "assert")
            st.pc = z3.And(st.pc, c)
            return st
        if k == "try":
            body_end = self.run_block(s["body"], st)
            outs = [body_end]
            for h in s["handlers"]:
                outs.append(self.run_block(h, st))
            self.approx = self.approx or bool(s["handlers"])
            return self.merge(outs)
        return st

    def run_if(self, s, st):
        st = st.copy()
        c = self.truth(self.ev(s["cond"], st))
        rec = self.branch_record(("if", s["line"], s.get("kind")), {
            "line": s["line"], "kind": s.get("kind", "if"), "text": s.get("text", ""), "thenSpan": s.get("thenSpan"),
            "elseSpan": s.get("elseSpan"), "elseLine": s.get("elseLine"), "hasElse": bool(s["else"]) or
            bool(s.get("elseLine")),
        })
        t_ok, f_ok = self.decide(st, c, rec)
        t_pc, f_pc = z3.And(st.pc, c), z3.And(st.pc, z3.Not(c))
        t_end = self.run_block(s["then"], st.copy(t_pc)) if t_ok else None
        f_end = self.run_block(s["else"], st.copy(f_pc)) if f_ok else None
        merged = self.merge([t_end, f_end])
        if t_end is not None and f_end is not None and t_end.pc.eq(t_pc) and f_end.pc.eq(f_pc):
            merged.pc = st.pc  # (pc ∧ c) ∨ (pc ∧ ¬c) is just pc
        return merged

    def loop_record(self, s):
        key = ("loop", s["line"])
        rec = self.loops.get(key)
        if rec is None:
            rec = self.loops[key] = {
                "line": s["line"], "kind": s["kind"], "text": s.get("text", ""), "span": s.get("span"),
                "arrivals": 0, "enter": False, "skip": False, "enterWitness": None, "skipWitness": None,
                "counts": set(), "beyond": False, "beyondWitness": None, "unroll": 0,
                "terminates": None, "ranking": None, "invariants": [], "infiniteWitness": None,
                "infiniteAt": None, "unknown": False, "exitWitnesses": {},
            }
        return rec

    def run_loop(self, s, st):
        st = self.run_block(s["init"], st)
        if st is None:
            return None
        st = self.run_block(s["pre"], st)
        if st is None:
            return None
        rec = self.loop_record(s)
        limit = UNROLL[min(self.depth, len(UNROLL) - 1)]
        rec["unroll"] = max(rec["unroll"], limit)
        modified = sorted(assigned_names(s["body"] + s["step"]))
        exits, breaks = [], []
        cur = st
        self.depth += 1
        recording = self.recording
        proved_bounded = True
        try:
            symbolic = 0
            relevant = control_names(s)
            loop_started = time.monotonic()
            for i in range(MAX_CONCRETE_ITERATIONS + 1):
                if cur is None:
                    break
                cur = cur.copy()
                c = self.truth(self.ev(s["cond"], cur))
                simple = z3.simplify(c)
                concrete = z3.is_true(simple) or z3.is_false(simple)
                at_limit = (not concrete and (symbolic >= limit or (
                    symbolic >= 2 and time.monotonic() - loop_started > LOOP_UNROLL_SECONDS))) \
                    or i == MAX_CONCRETE_ITERATIONS
                if concrete:
                    t_ok, f_ok = self.decide_concrete(rec, cur, z3.is_true(simple), i, at_limit)
                else:
                    t_ok, f_ok = self.decide_loop(rec, cur, c, i, at_limit)
                    symbolic += 1
                if f_ok:
                    exits.append(cur.copy(z3.And(cur.pc, z3.Not(c))))
                if not t_ok:
                    cur = None
                    break
                if at_limit:
                    proved_bounded = False
                    break
                head = cur
                body_in = cur.copy(z3.And(cur.pc, c))
                fresh_before = self.fresh_n
                nxt, frame = self.run_iteration(s, body_in)
                breaks.extend(frame.breaks)
                if recording and (frame.breaks or frame.leaves):
                    leave_pc = z3.Or(*[x.pc for x in frame.breaks + frame.leaves])
                    res, model = self.check(leave_pc)
                    if res == "sat":
                        rec["counts"].add(i + 1)
                        rec["exitWitnesses"].setdefault(i + 1, self.witness(model))
                if nxt is not None and recording and rec["infiniteWitness"] is None:
                    self.fixed_point(rec, head, nxt, [n for n in modified if n in relevant], i, fresh_before)
                cur = nxt
            if not proved_bounded and cur is not None:
                # The abstract state covers every iteration (its invariants hold from the loop entry on), so
                # its exits replace the unrolled ones: sound, and much smaller for the code after the loop.
                rec["beyond"] = True
                exits, breaks = self.beyond(s, rec, st, cur, modified)
            elif recording and rec["terminates"] is None and rec["infiniteWitness"] is None:
                rec["terminates"] = "bounded"
        finally:
            self.depth -= 1
        normal = self.merge(exits)
        if s["orelse"] and normal is not None:
            normal = self.run_block(s["orelse"], normal)
        return self.merge([normal] + breaks)

    def decide_concrete(self, rec, cur, value, i, at_limit=False):
        """Loop condition that simplified to a constant: one check of the path itself at most."""
        if not self.recording:
            return value, not value
        need = i == 0 or not value or (at_limit and rec["beyondWitness"] is None)
        if need:
            res, model = self.check(cur.pc, want_model=True)
            if res == "unsat":
                return False, False
            w = self.witness(model) if model is not None else None
            if i == 0:
                rec["arrivals"] += 1
                if value:
                    rec["enter"] = True
                    rec["enterWitness"] = rec["enterWitness"] or w
                else:
                    rec["skip"] = True
                    rec["skipWitness"] = rec["skipWitness"] or w
            if not value:
                rec["counts"].add(i)
                rec["exitWitnesses"].setdefault(i, w)
            elif at_limit:
                rec["beyondWitness"] = rec["beyondWitness"] or w
        return value, not value

    def decide_loop(self, rec, cur, c, i, at_limit=False):
        if not self.recording:
            return True, True
        t_res, t_model = self.check(z3.And(cur.pc, c))
        f_res, f_model = self.check(z3.And(cur.pc, z3.Not(c)))
        if i == 0:
            rec["arrivals"] += 1
            if t_res == "sat":
                rec["enter"] = True
                rec["enterWitness"] = rec["enterWitness"] or self.witness(t_model)
            if f_res == "sat":
                rec["skip"] = True
                rec["skipWitness"] = rec["skipWitness"] or self.witness(f_model)
        if f_res == "sat":
            rec["counts"].add(i)
            rec["exitWitnesses"].setdefault(i, self.witness(f_model))
        if t_res == "unknown" or f_res == "unknown":
            rec["unknown"] = True
        if t_res == "sat" and at_limit and rec["beyondWitness"] is None:
            rec["beyondWitness"] = self.witness(t_model)
        return t_res != "unsat", f_res != "unsat"

    def run_iteration(self, s, body_in):
        frame = Frame()
        self.frames.append(frame)
        try:
            end = self.run_block(s["body"], body_in)
        finally:
            self.frames.pop()
        nxt = self.merge([end] + frame.continues)
        if nxt is not None:
            nxt = self.run_block(s["step"], nxt)
        return nxt, frame

    def fixed_point(self, rec, head, nxt, modified, i, fresh_before):
        """An input whose control state (the variables the loop's conditions depend on) comes back unchanged
        after one iteration never stops: every later iteration repeats the same decisions."""
        eqs = []
        for name in modified:
            if self.mentions_fresh(nxt.env.get(name), fresh_before):
                return  # depends on a value we do not know (a call result, …): no claim
            before, after = head.env.get(name), nxt.env.get(name)
            if before is None or after is None:
                if before is None and after is None:
                    continue
                return
            eq = z3.simplify(self.equal(after, before))
            if z3.is_false(eq):
                return  # a control variable changed for every input: no repetition this iteration
            if not z3.is_true(eq):
                eqs.append(eq)
        res, model = self.check(z3.And(nxt.pc, *eqs) if eqs else nxt.pc)
        if res == "sat":
            rec["infiniteWitness"] = self.witness(model)
            rec["infiniteAt"] = i

    def mentions_fresh(self, value, since):
        if value is None:
            return False
        terms = [value.arr, value.length] if isinstance(value, SymArray) else [value]
        seen = set()
        while terms:
            t = terms.pop()
            if t.get_id() in seen:
                continue
            seen.add(t.get_id())
            if z3.is_const(t) and t.decl().kind() == z3.Z3_OP_UNINTERPRETED:
                name = t.decl().name()
                if "#" in name and name.rsplit("#", 1)[1].isdigit() and int(name.rsplit("#", 1)[1]) > since:
                    return True
            terms.extend(t.children())
            if len(seen) > 4000:
                return True
        return False

    def beyond(self, s, rec, entry, cur, modified):
        """Abstract all iterations: havoc what the loop changes and keep the inductive invariants."""
        recording = self.recording
        if recording:
            self.approx = True
        base = cur.copy()
        base.pc = z3.Or(entry.pc, cur.pc) if not entry.pc.eq(cur.pc) else entry.pc
        for name in modified:
            self.havoc_name(base, name)
        invariants = []
        if recording:
            invariants = self.houdini(s, entry, base, modified)
            rec["invariants"] = sorted({text for _, text in invariants} | set(rec["invariants"]))[:8]
        inv = z3.And(*[f(base) for f, _ in invariants]) if invariants else self.TRUE
        head = base.copy(z3.And(base.pc, inv))
        c = self.truth(self.ev(s["cond"], head))
        exits = []
        t_res = f_res = "sat"
        if recording:
            t_res, _ = self.check(z3.And(head.pc, c), want_model=False)
            f_res, _ = self.check(z3.And(head.pc, z3.Not(c)), want_model=False)
        if f_res != "unsat":
            exits.append(head.copy(z3.And(head.pc, z3.Not(c))))
        breaks = []
        if t_res != "unsat":
            body_in = head.copy(z3.And(head.pc, c))
            nxt, frame = self.run_iteration(s, body_in)
            breaks = frame.breaks
            if recording:
                if f_res == "unsat" and not frame.breaks and not frame.leaves and rec["infiniteWitness"] is None:
                    # Even the over-approximation of all iterations can never leave the loop.
                    rec["terminates"] = "never"
                    rec["infiniteWitness"] = rec["beyondWitness"]
                elif rec["terminates"] != "never":
                    self.ranking(s, rec, head, c, nxt, modified)
        return exits, breaks

    def int_vars(self, st, names):
        return [n for n in names if n in st.env and not isinstance(st.env[n], SymArray) and z3.is_int(st.env[n])]

    def atoms(self, e, out):
        if not isinstance(e, E):
            return out
        if e.op == "bin" and e.args[0] in COMPARISONS:
            out.append(e)
        elif e.op in ("bin", "un", "ite"):
            for x in e.args:
                if isinstance(x, E):
                    self.atoms(x, out)
        return out

    def houdini(self, s, cur, base, modified):
        """Linear facts that hold when the loop is entered (``cur``) and are preserved by every iteration."""
        hidden = s.get("hidden", {})
        names = self.int_vars(base, modified)
        saved = self.recording
        self.recording = False
        try:
            probe = base.copy()
            c = self.truth(self.ev(s["cond"], probe))
            nxt, _ = self.run_iteration(s, probe.copy(z3.And(probe.pc, c)))
        finally:
            self.recording = saved
        anchors = [("0", lambda st: z3.IntVal(0, self.ctx))]
        for atom in self.atoms(s["cond"], []):
            for side in atom.args[1:]:
                text = expr_text(side, hidden)
                anchors.append((text, lambda st, side=side: self.pure(side, st)))
        cands = []
        for n in names:
            label = hidden.get(n, n.split("@")[0].lstrip("§"))
            v0 = cur.env.get(n)
            if v0 is not None and not isinstance(v0, SymArray) and z3.is_int(v0):
                cands.append((lambda st, n=n, v0=v0: self.num(st.env[n]) >= v0, f"{label} ≥ 루프 진입 시 값"))
                cands.append((lambda st, n=n, v0=v0: self.num(st.env[n]) <= v0, f"{label} ≤ 루프 진입 시 값"))
                step = None
                if nxt is not None and n in nxt.env and not isinstance(nxt.env[n], SymArray):
                    step = self.const_int(self.num(nxt.env[n]) - self.num(base.env[n]))
                if step is not None and abs(step) >= 2:
                    m = z3.IntVal(abs(step), self.ctx)
                    cands.append((lambda st, n=n, v0=v0, m=m: (self.num(st.env[n]) - v0) % m == 0,
                                  f"{label} ≡ 루프 진입 시 값 (mod {abs(step)})"))
            for text, f in anchors:
                if text == label:
                    continue
                cands.append((lambda st, n=n, f=f: self.cmp_ok(st.env[n], f(st), ">="), f"{label} ≥ {text}"))
                cands.append((lambda st, n=n, f=f: self.cmp_ok(st.env[n], f(st), "<="), f"{label} ≤ {text}"))
        cands = cands[:HOUDINI_CANDIDATES]
        alive = []
        for f, text in cands:
            try:
                formula = z3.And(cur.pc, z3.Not(f(cur.copy())))
            except (z3.Z3Exception, TypeError, AttributeError, KeyError):
                continue
            res, _ = self.check(formula, want_model=False)
            if res == "unsat":
                alive.append((f, text))
        if not alive or nxt is None:
            return alive
        for _ in range(4):
            assume = z3.And(*[f(base) for f, _ in alive])
            keep = []
            for f, text in alive:
                try:
                    res, _ = self.check(z3.And(nxt.pc, assume, z3.Not(f(nxt))), want_model=False)
                except (z3.Z3Exception, KeyError):
                    res = "sat"
                if res == "unsat":
                    keep.append((f, text))
            if len(keep) == len(alive):
                break
            alive = keep
            if not alive:
                break
        return alive

    def cmp_ok(self, a, b, op):
        a, b = self.unify(a, b)
        return a >= b if op == ">=" else a <= b

    def pure(self, e, st):
        """Evaluate a side-effect-free expression without recording anything."""
        saved = self.recording
        self.recording = False
        try:
            return self.num(self.ev(e, st.copy()))
        finally:
            self.recording = saved

    def ranking(self, s, rec, head, c, nxt, modified):
        hidden = s.get("hidden", {})
        if nxt is None:
            rec["terminates"] = rec["terminates"] or "bounded"
            return
        cands = []
        for atom in self.atoms(s["cond"], []):
            op, l, r = atom.args
            if op in ("<", "<="):
                cands.append(E("bin", "-", r, l))
            elif op in (">", ">="):
                cands.append(E("bin", "-", l, r))
            elif op == "!=":
                cands += [E("bin", "-", r, l), E("bin", "-", l, r)]
        for n in self.int_vars(head, modified):
            cands += [E("var", n), E("un", "-", E("var", n))]
        for f in cands[:24]:
            try:
                before = self.pure(f, head)
                after = self.pure(f, nxt)
            except (z3.Z3Exception, AttributeError):
                continue
            if not (z3.is_int(before) and z3.is_int(after)):
                continue
            res, _ = self.check(z3.And(nxt.pc, z3.Not(z3.And(after < before, before >= 0))), want_model=False)
            if res == "unsat":
                text = expr_text(f, hidden)
                if rec["terminates"] in (None, "ranking"):
                    rec["terminates"] = "ranking"
                    rec["ranking"] = text
                return
        if rec["terminates"] in (None, "bounded"):
            rec["terminates"] = rec["terminates"] if rec["terminates"] == "never" else "unknown"

    # ---- driver ----
    def analyze_function(self, fn):
        self.branches = {}
        self.loops = {}
        self.warnings = {}
        self.exits = []
        self.notes = set()
        self.approx = False
        self.depth = 0
        self.frames = []
        st = self.setup(fn)
        truncated = False
        start_checks = self.checks
        started = time.monotonic()
        try:
            self.run_block(fn["body"], st)
        except Budget:
            truncated = True
        except RecursionError:
            truncated = True
        except z3.Z3Exception as err:
            truncated = True
            self.notes.add(f"Z3 오류: {err}")
        return self.report(fn, truncated, self.checks - start_checks, time.monotonic() - started)

    def report(self, fn, truncated, checks, elapsed):
        branches = []
        for rec in sorted(self.branches.values(), key=lambda r: r["line"]):
            if rec["unknown"] and not (rec["true"] and rec["false"]):
                verdict = "unknown"
            elif rec["true"] and rec["false"]:
                verdict = "both"
            elif rec["true"]:
                verdict = "always"
            elif rec["false"]:
                verdict = "never"
            else:
                verdict = "unreachable"
            branches.append({
                "line": rec["line"], "kind": rec["kind"], "text": rec["text"], "verdict": verdict,
                "trueWitness": rec["trueWitness"], "falseWitness": rec["falseWitness"],
                "thenSpan": rec["thenSpan"], "elseSpan": rec["elseSpan"], "elseLine": rec["elseLine"],
                "hasElse": rec["hasElse"], "arrivals": rec["arrivals"],
            })
        loops = []
        for rec in sorted(self.loops.values(), key=lambda r: r["line"]):
            counts = sorted(rec["counts"])
            terminates = rec["terminates"]
            if rec["infiniteWitness"] is not None:
                terminates = "never" if terminates == "never" or rec["infiniteAt"] is not None else terminates
            if not rec["arrivals"]:
                terminates = "unreachable"
            min_iter = counts[0] if counts else None
            max_iter = None if rec["beyond"] or rec["infiniteWitness"] is not None else (counts[-1] if counts else None)
            example_counts = {}
            for n in counts[:3] + counts[-2:]:
                w = rec["exitWitnesses"].get(n)
                if w is not None:
                    example_counts[str(n)] = w
            loops.append({
                "line": rec["line"], "kind": rec["kind"], "text": rec["text"], "span": rec["span"],
                "reachable": rec["arrivals"] > 0, "canEnter": rec["enter"], "canSkip": rec["skip"],
                "enterWitness": rec["enterWitness"], "skipWitness": rec["skipWitness"],
                "minIterations": min_iter, "maxIterations": max_iter, "unroll": rec["unroll"],
                "beyondUnroll": rec["beyond"], "beyondWitness": rec["beyondWitness"],
                "terminates": terminates or ("bounded" if rec["arrivals"] else "unreachable"),
                "ranking": rec["ranking"], "invariants": rec["invariants"],
                "infiniteWitness": rec["infiniteWitness"], "iterationExamples": example_counts,
                "unknown": rec["unknown"],
            })
        warnings = sorted(self.warnings.values(), key=lambda w: (w["line"], w["kind"]))
        return {
            "name": fn["name"], "line": fn["line"], "endLine": fn["endLine"],
            "params": [{k: p.get(k) for k in ("name", "type", "sort", "nonneg")} for p in fn["params"]],
            "module": bool(fn.get("module")), "branches": branches, "loops": loops, "warnings": warnings,
            "approx": self.approx, "truncated": truncated, "checks": checks, "elapsed": round(elapsed, 3),
            "notes": sorted(self.notes),
        }


# --------------------------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------------------------

def language_for(language, path=""):
    if language in LANGUAGE_NAMES:
        return language
    if language == "c":
        return "cpp"
    ext = path[path.rfind("."):].lower() if "." in path else ""
    return EXTENSIONS.get(ext)


def available():
    return z3 is not None


def analyze(source, language, path="", function=None, time_budget=TIME_BUDGET):
    if z3 is None:
        raise AnalysisError("서버에 Z3(z3-solver)가 설치되어 있지 않습니다.")
    lang = language_for(language, path)
    if lang is None:
        raise AnalysisError("분기 분석은 Python · C/C++ · Java · JavaScript · Rust 파일만 지원합니다.")
    if not isinstance(source, str):
        raise AnalysisError("분석할 코드 문자열이 필요합니다.")
    if len(source.encode("utf-8")) > MAX_SOURCE:
        raise AnalysisError("코드가 64 KiB를 넘어 분석할 수 없습니다.")
    started = time.monotonic()
    try:
        if lang == "python":
            fns = PythonFrontend(source).functions()
        else:
            fns = BraceFrontend(source, lang).functions()
    except RecursionError as err:
        raise AnalysisError("코드가 너무 깊게 중첩되어 분석할 수 없습니다.") from err
    fns = fns[:MAX_FUNCTIONS]
    from .effects import analyze_effects
    side_effects = {id(f): e for f, e in zip(fns, analyze_effects(fns, lang))}
    if function:
        fns = [f for f in fns if f["name"] == function or f["name"].split("::")[-1] == function]
    deadline = started + time_budget
    engine = Engine(lang, deadline)
    results = []
    skipped = []
    for fn in fns:
        if time.monotonic() > deadline:
            skipped.append(fn["name"])
            continue
        # Each function gets a fair share of what is left so one hard loop cannot starve the rest.
        share = (deadline - time.monotonic()) / max(1, len(fns) - len(results) - len(skipped))
        engine.deadline = min(deadline, time.monotonic() + max(share, 0.5))
        results.append(engine.analyze_function(fn))
        results[-1]["sideEffects"] = None if fn.get("module") else side_effects[id(fn)]
    summary = {"branches": 0, "always": 0, "never": 0, "unreachable": 0, "both": 0, "unknown": 0,
               "loops": 0, "infinite": 0, "warnings": 0, "impure": 0}
    for r in results:
        for b in r["branches"]:
            summary["branches"] += 1
            summary[b["verdict"]] += 1
        summary["loops"] += len(r["loops"])
        summary["infinite"] += sum(1 for lp in r["loops"] if lp["terminates"] == "never")
        summary["warnings"] += len(r["warnings"])
        summary["impure"] += bool(r["sideEffects"] and not r["sideEffects"]["pure"])
    return {
        "language": lang, "languageName": LANGUAGE_NAMES[lang], "functions": results, "skipped": skipped,
        "summary": summary, "solver": {"name": "Z3", "version": z3.get_version_string(), "checks": engine.checks,
                                       "timeouts": engine.timeouts},
        "elapsed": round(time.monotonic() - started, 3),
        "model": "정수는 오버플로 없는 수학적 정수, 실수는 유리수로 다룹니다. 포인터 별칭과 외부 함수의 부작용은 "
                 "고려하지 않으며, 알 수 없는 호출 결과는 임의 값으로 둡니다."
                 + (" JavaScript의 타입 없는 매개변수는 정수로 가정합니다." if lang == "javascript" else ""),
    }
