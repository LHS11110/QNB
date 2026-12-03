"""Extract function signatures and source spans for Lean verification bindings."""
import ast
import re

MAX_FUNCTIONS = 40

LANGUAGE_NAMES = {
    "python": "Python", "cpp": "C/C++", "java": "Java", "javascript": "JavaScript", "rust": "Rust",
}
EXTENSIONS = {
    ".py": "python", ".c": "cpp", ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp", ".h": "cpp", ".hpp": "cpp",
    ".java": "java", ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript", ".ts": "javascript",
    ".rs": "rust",
}


def language_for(language, path=""):
    if language in LANGUAGE_NAMES:
        return language
    if language == "c":
        return "cpp"
    ext = path[path.rfind("."):].lower() if "." in path else ""
    return EXTENSIONS.get(ext)


def python_functions(source):
    tree = ast.parse(source)
    functions = []

    def visit(node, prefix):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = prefix + child.name
                args = child.args
                params = []
                for arg in args.posonlyargs + args.args + args.kwonlyargs:
                    if arg in args.posonlyargs + args.args and arg.arg in ("self", "cls"):
                        continue
                    annotation = ast.get_source_segment(source, arg.annotation) if arg.annotation else ""
                    params.append({"name": arg.arg, "type": " ".join(annotation.split())[:160]})
                functions.append({"name": name, "line": child.lineno, "endLine": child.end_lineno,
                                  "startLine": min([child.lineno] + [d.lineno for d in child.decorator_list]),
                                  "params": params})
                visit(child, name + ".")
            elif isinstance(child, ast.ClassDef):
                visit(child, prefix + child.name + ".")
            else:
                visit(child, prefix)

    visit(tree, "")
    return sorted(functions, key=lambda fn: fn["line"])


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


class BraceFrontend:
    def __init__(self, source, language):
        self.source = source
        self.lang = language
        self.rust = language == "rust"
        self.js = language == "javascript"
        self.toks, self.clean = tokenize(source)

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
        raise ValueError("Unclosed delimiter")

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
            except ValueError:
                fn = None
            if fn:
                out.append(fn[0])
                j = fn[1] + 1
                if len(out) >= MAX_FUNCTIONS:
                    break
                continue
            j += 1
        return out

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
        end = self.match_close(m)
        return {"name": name, "line": self.toks[j].line, "endLine": self.toks[end].line, "params": params}, end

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
        end = self.match_close(close + 1)
        return {"name": name, "line": self.toks[j].line, "endLine": self.toks[end].line,
                "params": [p for p in params if p]}, end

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
        end = self.match_close(m)
        name = self.toks[j].text
        if prev is not None and prev.text == "::" and j >= 2:
            name = f"{self.toks[j - 2].text}::{name}"
        return {"name": name, "line": self.toks[j].line, "endLine": self.toks[end].line,
                "params": [p for p in params if p]}, end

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
        return {"name": name, "type": type_text.strip()}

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
        return {"name": pattern[0].text, "type": " ".join(type_text.split())}
