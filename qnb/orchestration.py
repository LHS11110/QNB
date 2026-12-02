"""Agent orchestrations as plain node graphs (``.orch`` files) that the CLI agent carries out.

A file holds one or more ``orchestration`` blocks. A block declares nodes and then flows — directed
acyclic graphs of those nodes written as connections::

    # 고객 문의 처리
    orchestration Support
      cache tone = "답은 한국어로, 세 문장 이내로 쓴다."
      input ticket : text
      route triage = "버그 신고인지 기능 제안인지 고른다" -> bug, idea
      prompt diagnose = "재현 절차와 원인 후보를 정리한다"
      web research = "비슷한 기능 사례를 찾는다"
      database log = "ideas 테이블에 저장하고 비슷한 제안 수를 센다"
      prompt pitch = "조사와 기록을 근거로 답한다"
      function sign = python agents/support.py:sign
      output show : markdown
      group Careful { diagnose, pitch } = "근거 없이 단정하지 않는다"

      flow handle
        ticket -> triage
        triage.bug -> diagnose -> sign
        triage.idea -> research, log
        research, log -> pitch -> sign
        sign -> show

Node kinds: ``prompt`` · ``route`` · ``mux`` · ``database`` · ``web`` are performed by the CLI agent
(QNB never calls a model); ``function`` (workspace Python), ``tool`` (a QNB MCP tool), ``input`` and
``output`` are done by the server. A node runs once every incoming connection has resolved; its input
is the one incoming value, or ``{source: value}`` when several arrive. ``route`` / ``mux`` pick one of
their named outputs (``triage.bug``); connections from the other outputs are skipped, and so is a node
none of whose inputs arrived.
"""
from __future__ import annotations

import base64
import json
import re

IDENT = r"[A-Za-z_][A-Za-z0-9_]*"
_IDENT_RE = re.compile(rf"^{IDENT}$")
AGENT_KINDS = ("prompt", "route", "mux", "database", "web")
SERVER_KINDS = ("function", "tool", "input", "output")
NODE_KINDS = AGENT_KINDS + SERVER_KINDS
MEDIA = ("text", "image", "audio", "pdf", "csv", "file", "json")
OUTPUT_FORMATS = ("text", "markdown", "json", "image", "audio", "pdf", "csv", "file")
RESERVED = set(NODE_KINDS) | {"orchestration", "flow", "group", "cache", "layout", "python", "file", "input"}
EXCLUDED_TOOLS = {"qnb_editor_wait_for_change"}
MAX_VALUE_BYTES = 1 << 20
PREVIEW_CHARS = 600
GLYPH = {"prompt": "✎", "route": "⎇", "mux": "⋈", "database": "⛁", "web": "🌐", "function": "ƒ", "tool": "⚙",
         "input": "⇥", "output": "⇤"}


class OrchestrationError(ValueError):
    def __init__(self, message, line=None):
        super().__init__(message)
        self.line = line


# --------------------------------------------------------------------------- model

class Node:
    def __init__(self, kind, name, line, **fields):
        self.kind, self.name, self.line = kind, name, line
        self.prompt = fields.get("prompt", "")        # instruction for agent kinds
        self.ports = list(fields.get("ports", []))    # route / mux outputs
        self.python = fields.get("python")            # {"path", "function"} for function / route
        self.tool = fields.get("tool")                # {"tool", "args"} for tool
        self.media = fields.get("media", "json")      # input
        self.default = fields.get("default")          # input: {"file"} | {"value"} | None
        self.format = fields.get("format", "markdown")  # output
        self.raw = fields.get("raw")                  # declaration text, kept until the node is edited

    @property
    def by_agent(self):
        """Performed by the CLI agent (a route decided by a Python function is done by the server)."""
        return self.kind in AGENT_KINDS and not (self.kind == "route" and self.python)

    def body(self):
        """The declaration after ``kind name``."""
        k = self.kind
        if k == "input":
            text = f" : {self.media}"
            if self.default:
                text += f" = file {_q(self.default['file'])}" if "file" in self.default else \
                    f" = {json.dumps(self.default['value'], ensure_ascii=False)}"
            return text
        if k == "output":
            return f" : {self.format}"
        if k == "function":
            return f" = python {self.python['path'].lstrip('/')}:{self.python['function']}"
        if k == "tool":
            return f" = {self.tool['text']}"
        head = f"python {self.python['path'].lstrip('/')}:{self.python['function']}" if self.python else _q(self.prompt)
        if k in ("route", "mux"):
            return f" = {head} -> {', '.join(self.ports)}"
        return f" = {head}"

    def text(self):
        return self.raw if self.raw is not None else f"  {self.kind} {self.name}{self.body()}"

    def executor_text(self):
        if self.kind == "function" or (self.kind == "route" and self.python):
            return f"python {self.python['path'].lstrip('/')}:{self.python['function']}"
        if self.kind == "tool":
            return self.tool["text"]
        if self.kind == "input":
            if not self.default:
                return "(호출 때 입력)"
            return f"file {self.default['file']}" if "file" in self.default else json.dumps(self.default["value"], ensure_ascii=False)
        if self.kind == "output":
            return self.format
        return self.prompt

    def to_json(self, orch):
        out = {"name": self.name, "kind": self.kind, "line": self.line, "byAgent": self.by_agent,
               "glyph": GLYPH[self.kind], "executor": self.executor_text(),
               "groups": [g.name for g in orch.groups_of(self.name)]}
        if self.kind in AGENT_KINDS:
            out["prompt"] = self.prompt
        if self.kind in ("route", "mux"):
            out["ports"] = self.ports
        if self.python:
            out["python"] = f"{self.python['path'].lstrip('/')}:{self.python['function']}"
        if self.kind == "tool":
            out["tool"] = self.tool["text"]
        if self.kind == "input":
            out["media"] = self.media
            if self.default:
                out["default"] = self.default
        if self.kind == "output":
            out["format"] = self.format
        return out


class Flow:
    def __init__(self, name, line, edges=None, lines=None):
        self.name, self.line = name, line
        self.edges = list(edges or [])   # (source, port | None, target) in declaration order
        self.lines = lines               # original connection lines, kept until the flow is edited

    def nodes(self):
        seen = []
        for a, _, b in self.edges:
            for n in (a, b):
                if n not in seen:
                    seen.append(n)
        return seen

    def incoming(self, name):
        return [e for e in self.edges if e[2] == name]

    def outgoing(self, name):
        return [e for e in self.edges if e[0] == name]

    def text(self):
        if self.lines is not None:
            body = self.lines
        else:
            grouped = {}
            for a, p, b in self.edges:   # `a -> b, c` for connections from the same output
                grouped.setdefault((a, p), []).append(b)
            body = [f"    {a}{'.' + p if p else ''} -> {', '.join(bs)}" for (a, p), bs in grouped.items()]
        return [f"  flow {self.name}"] + body


class Group:
    def __init__(self, name, line, members, preprompt="", raw=None):
        self.name, self.line, self.members, self.preprompt, self.raw = name, line, list(members), preprompt, raw

    def text(self):
        if self.raw is not None:
            return self.raw
        return f"  group {self.name} {{ {', '.join(self.members)} }}" + (f" = {_q(self.preprompt)}" if self.preprompt else "")


class Cache:
    def __init__(self, name, line, source, raw=None):
        self.name, self.line, self.source, self.raw = name, line, source, raw

    def text(self):
        if self.raw is not None:
            return self.raw
        src = f"file {_q(self.source['file'])}" if "file" in self.source else _q(self.source["value"])
        return f"  cache {self.name} = {src}"


class Orchestration:
    def __init__(self, name, line):
        self.name, self.line = name, line
        self.items = []          # declarations in file order (nodes, flows, groups, caches, comments)
        self.nodes, self.flows, self.groups, self.caches = {}, {}, {}, {}
        self.layout = {}         # node name -> [x, y] (the graph editor's positions)

    def names(self):
        return set(self.nodes) | set(self.flows) | set(self.groups) | set(self.caches)

    def groups_of(self, node):
        return [g for g in self.groups.values() if node in g.members]

    def add(self, item):
        table = {Node: self.nodes, Flow: self.flows, Group: self.groups, Cache: self.caches}[type(item)]
        table[item.name] = item
        # keep like declarations together: caches, nodes, groups, flows
        rank = {Cache: 0, Node: 1, Group: 2, Flow: 3}
        at = len(self.items)
        for i, it in enumerate(self.items):
            if not isinstance(it, str) and rank[type(it)] > rank[type(item)]:
                at = i
                break
        if at < len(self.items):   # inserted before a later section: a comment belongs to what follows it
            while at > 0 and isinstance(self.items[at - 1], str):
                at -= 1
        self.items.insert(at, item)

    def remove(self, item):
        self.items.remove(item)
        {Node: self.nodes, Flow: self.flows, Group: self.groups, Cache: self.caches}[type(item)].pop(item.name)

    def render(self):
        lines = [f"orchestration {self.name}"]
        for it in self.items:
            if isinstance(it, str):
                lines.append(it)
            elif isinstance(it, Flow):
                if lines[-1].strip():
                    lines.append("")
                lines += it.text()
            else:
                lines.append(it.text())
        if self.layout:
            if lines[-1].strip():
                lines.append("")
            lines.append("  layout " + ", ".join(f"{n} {round(x)} {round(y)}" for n, (x, y) in self.layout.items()))
        return "\n".join(lines)

    def validate(self):
        """Every connection names a node, ports exist, inputs have no incoming connections, no cycles."""
        for g in self.groups.values():
            for m in g.members:
                if m not in self.nodes:
                    raise OrchestrationError(f"그룹 `{g.name}`의 `{m}`은 이 오케스트레이션의 노드가 아닙니다.", g.line)
        for f in self.flows.values():
            if not f.edges:
                raise OrchestrationError(f"플로 `{f.name}`에 연결이 없습니다. 아래 줄에 `a -> b`를 적으세요.", f.line)
            for a, port, b in f.edges:
                for n in (a, b):
                    if n not in self.nodes:
                        raise OrchestrationError(f"플로 `{f.name}`의 `{n}`은 선언된 노드가 아닙니다.", f.line)
                src, dst = self.nodes[a], self.nodes[b]
                if src.kind in ("route", "mux"):
                    if port is None:
                        raise OrchestrationError(f"`{a}`은 갈래를 고르는 노드입니다. `{a}.{src.ports[0]} -> {b}`처럼 "
                                                 f"출구({', '.join(src.ports)})를 적으세요.", f.line)
                    if port not in src.ports:
                        raise OrchestrationError(f"`{a}`에는 출구 `{port}`가 없습니다 ({', '.join(src.ports)}).", f.line)
                elif port is not None:
                    raise OrchestrationError(f"`{a}.{port}`: 출구는 route·mux 노드에만 있습니다.", f.line)
                if dst.kind == "input":
                    raise OrchestrationError(f"입력 노드 `{b}`로 들어가는 연결은 만들 수 없습니다.", f.line)
                if a == b:
                    raise OrchestrationError(f"`{a}`가 자기 자신으로 이어집니다.", f.line)
            topo(f)
        for n in [n for n in self.layout if n not in self.nodes]:
            del self.layout[n]


def topo(flow):
    """Nodes of a flow in an order where every node comes after its sources (errors on a cycle)."""
    nodes = flow.nodes()
    indeg = {n: 0 for n in nodes}
    for _, _, b in flow.edges:
        indeg[b] += 1
    order = [n for n in nodes if indeg[n] == 0]
    i = 0
    while i < len(order):
        for _, _, b in flow.outgoing(order[i]):
            indeg[b] -= 1
            if indeg[b] == 0:
                order.append(b)
        i += 1
    if len(order) != len(nodes):
        cyc = [n for n in nodes if indeg[n] > 0]
        raise OrchestrationError(f"플로 `{flow.name}`에 순환이 있습니다 ({', '.join(cyc)}). 연결은 한 방향으로만 흘러야 합니다.",
                                 flow.line)
    return order


# --------------------------------------------------------------------------- parsing

def _q(text):
    return json.dumps(text, ensure_ascii=False)


def _string_prefix(text, line, what):
    """A leading JSON string and the rest of the text."""
    try:
        value, end = json.JSONDecoder().raw_decode(text)
    except json.JSONDecodeError:
        value, end = None, 0
    if not isinstance(value, str):
        raise OrchestrationError(f"{what}는 \"따옴표로 감싼 문자열\"이어야 합니다.", line)
    return value, text[end:].strip()


def _python(text, line):
    m = re.match(r"^python\s+([^\s:]+\.py)\s*:\s*([A-Za-z_][A-Za-z0-9_]*)$", text.strip())
    if not m:
        raise OrchestrationError("함수는 `python <파일.py>:<함수>`로 적습니다.", line)
    if ".." in m.group(1).split("/"):
        raise OrchestrationError("Python 경로에 `..`을 쓸 수 없습니다.", line)
    return {"path": "/" + m.group(1).lstrip("/"), "function": m.group(2)}


def _ports(text, line, name):
    ports = [p.strip() for p in text.split(",") if p.strip()]
    if len(ports) < 2 or not all(_IDENT_RE.match(p) for p in ports) or len(set(ports)) != len(ports):
        raise OrchestrationError(f"`{name}`의 출구는 `-> a, b`처럼 서로 다른 이름 둘 이상입니다.", line)
    return ports


def _tool(text, line):
    m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s*(?:\((.*)\))?$", text.strip())
    if not m:
        raise OrchestrationError("도구 노드는 `tool 이름 = qnb_도구(인자 = input)`처럼 적습니다.", line)
    args = _tool_args(m.group(2), line) if m.group(2) is not None else None
    return {"tool": m.group(1), "args": args, "text": text.strip()}


def _split_top(text, sep=","):
    parts, depth, quoted, buf = [], 0, False, ""
    for i, ch in enumerate(text):
        if quoted:
            buf += ch
            if ch == '"' and text[i - 1] != "\\":
                quoted = False
            continue
        if ch == '"':
            quoted = True
        elif ch in "[{(":
            depth += 1
        elif ch in "]})":
            depth -= 1
        elif ch == sep and depth == 0:
            parts.append(buf)
            buf = ""
            continue
        buf += ch
    if buf.strip():
        parts.append(buf)
    return parts


def _tool_args(text, line):
    args = {}
    for part in _split_top(text or ""):
        m = re.match(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.+?)\s*$", part)
        if not m:
            raise OrchestrationError(f"도구 인자 `{part.strip()}`는 `이름 = 값` 형식이어야 합니다.", line)
        value = m.group(2)
        if re.match(r"^input(?:\.[A-Za-z_][A-Za-z0-9_]*|\[\d+\])*$", value):
            args[m.group(1)] = {"input": value}
        else:
            try:
                args[m.group(1)] = {"value": json.loads(value)}
            except json.JSONDecodeError:
                raise OrchestrationError(f"도구 인자 `{m.group(1)}`의 값은 `input`, `input.필드` 또는 JSON이어야 합니다.", line) from None
    return args


def _source(text, line, what):
    m = re.match(r'^file\s+(".*")$', text.strip())
    if m:
        path, rest = _string_prefix(m.group(1), line, "파일 경로")
        if ".." in path.split("/"):
            raise OrchestrationError(f"{what} 파일 경로에 `..`을 쓸 수 없습니다.", line)
        return {"file": "/" + path.lstrip("/")}
    try:
        return {"value": json.loads(text)}
    except json.JSONDecodeError:
        raise OrchestrationError(f"{what}의 값은 `file \"경로\"` 또는 JSON이어야 합니다.", line) from None


def parse_node(kind, rest, line, raw=None):
    m = re.match(rf"^({IDENT})\s*(.*)$", rest)
    if not m:
        raise OrchestrationError(f"`{kind} <이름> …` 형식으로 쓰세요.", line)
    name, tail = m.group(1), m.group(2).strip()
    if kind == "input":
        m2 = re.match(r"^(?::\s*([a-z]+))?\s*(?:=\s*(.+))?$", tail)
        if not m2:
            raise OrchestrationError("`input 이름 : text|image|audio|pdf|csv|file|json [= 기본값]` 형식으로 쓰세요.", line)
        media = m2.group(1) or "json"
        if media not in MEDIA:
            raise OrchestrationError(f"입력 종류는 {', '.join(MEDIA)} 중 하나입니다.", line)
        default = _source(m2.group(2), line, "입력 노드") if m2.group(2) else None
        return Node("input", name, line, media=media, default=default, raw=raw)
    if kind == "output":
        m2 = re.match(r"^(?::\s*([a-z]+))?$", tail)
        fmt = (m2.group(1) if m2 else None) or "markdown"
        if not m2 or fmt not in OUTPUT_FORMATS:
            raise OrchestrationError(f"`output 이름 [: {'|'.join(OUTPUT_FORMATS)}]` 형식으로 쓰세요.", line)
        return Node("output", name, line, format=fmt, raw=raw)
    if not tail.startswith("="):
        raise OrchestrationError(f"`{kind} {name} = …` 형식으로 쓰세요.", line)
    body = tail[1:].strip()
    if kind == "function":
        return Node(kind, name, line, python=_python(body, line), raw=raw)
    if kind == "tool":
        return Node(kind, name, line, tool=_tool(body, line), raw=raw)
    if kind in ("route", "mux"):
        if "->" not in body:
            raise OrchestrationError(f"`{kind} {name} = \"지시\" -> a, b`처럼 출구를 적으세요.", line)
        if body.startswith("python"):
            head, _, ports = body.rpartition("->")
            if kind == "mux":
                raise OrchestrationError("멀티플렉서는 CLI 에이전트가 고릅니다. 지시 문자열을 쓰세요.", line)
            return Node(kind, name, line, python=_python(head, line), ports=_ports(ports, line, name), raw=raw)
        prompt, rest2 = _string_prefix(body, line, "지시")
        if not rest2.startswith("->"):
            raise OrchestrationError(f"`{kind} {name} = \"지시\" -> a, b`처럼 출구를 적으세요.", line)
        return Node(kind, name, line, prompt=prompt, ports=_ports(rest2[2:], line, name), raw=raw)
    prompt, rest2 = _string_prefix(body, line, "지시")
    if rest2:
        raise OrchestrationError(f"지시 문자열 뒤에 `{rest2}`이 남았습니다.", line)
    return Node(kind, name, line, prompt=prompt, raw=raw)


def _endpoints(text, line, side):
    out = []
    for item in (x.strip() for x in text.split(",")):
        m = re.match(rf"^({IDENT})(?:\.({IDENT}))?$", item)
        if not m:
            raise OrchestrationError(f"연결의 `{item}`은 노드 이름(또는 `노드.출구`)이 아닙니다.", line)
        if side == "target" and m.group(2):
            raise OrchestrationError(f"`{item}`: 출구는 화살표 왼쪽에만 적습니다.", line)
        out.append((m.group(1), m.group(2)))
    return out


def parse_edges(text, line):
    """``a -> b, c -> d`` → [(a, None, b), (a, None, c), (b, None, d), (c, None, d)]."""
    segs = [s.strip() for s in re.split(r"->|→", text)]
    if len(segs) < 2 or not all(segs):
        raise OrchestrationError("연결은 `a -> b` 형식입니다.", line)
    edges = []
    for left, right in zip(segs, segs[1:]):
        for a, port in _endpoints(left, line, "source"):
            for b, _ in _endpoints(right, line, "target"):
                if (a, port, b) not in edges:
                    edges.append((a, port, b))
    return edges


def split_blocks(source):
    """``[(header line, [(line, text), …])]`` for each ``orchestration`` block (comments and blanks kept)."""
    blocks, cur = [], None
    for i, text in enumerate(source.replace("\r\n", "\n").split("\n"), start=1):
        if not text.strip():
            if cur is not None:
                cur[1].append((i, text))
            continue
        if not text[0].isspace():
            if text.lstrip().startswith("#"):
                cur = None
                continue
            if not re.match(r"^orchestration\b", text):
                raise OrchestrationError(f"`{text.strip()[:40]}`: 파일의 맨 앞에는 `orchestration <이름>` 블록이나 # 주석만 옵니다.", i)
            cur = (i, [])
            blocks.append((cur[0], text.strip(), cur[1]))
            continue
        if cur is None:
            raise OrchestrationError("들여 쓴 줄이 `orchestration <이름>` 블록 밖에 있습니다.", i)
        cur[1].append((i, text))
    return blocks


def parse_block(line, header, body):
    m = re.match(rf"^orchestration\s+({IDENT})\s*$", header)
    if not m:
        raise OrchestrationError("`orchestration <이름>` 형식으로 쓰세요.", line)
    o = Orchestration(m.group(1), line)
    flow = None
    for at, text in body:
        stripped = text.strip()
        indent = len(text) - len(text.lstrip())
        if flow is not None:
            if not stripped:
                blanks += 1
                continue
            if indent > flow[1]:
                if not stripped.startswith("#"):
                    for e in parse_edges(stripped, at):
                        if e not in flow[0].edges:
                            flow[0].edges.append(e)
                flow[0].lines += [""] * blanks + [text.rstrip()]
                blanks = 0
                continue
            flow = None
        if not stripped or stripped.startswith("#"):
            if stripped:
                o.items.append(text.rstrip())
            continue
        word, _, rest = stripped.partition(" ")
        rest = rest.strip()
        if word in ("layout",):
            for part in rest.split(","):
                bits = part.split()
                if len(bits) == 3 and _IDENT_RE.match(bits[0]):
                    try:
                        o.layout[bits[0]] = [float(bits[1]), float(bits[2])]
                    except ValueError:
                        pass
            continue
        name = (re.match(rf"^({IDENT})", rest) or [None, ""])[1]
        if word in NODE_KINDS or word in ("flow", "group", "cache"):
            if not name:
                raise OrchestrationError(f"`{word}` 뒤에 이름이 필요합니다.", at)
            if name in o.names() or name in RESERVED:
                raise OrchestrationError(f"`{name}`은 이미 쓰인 이름입니다.", at)
        if word in NODE_KINDS:
            o.add(parse_node(word, rest, at, raw=text.rstrip()))
        elif word == "flow":
            if rest != name:
                raise OrchestrationError("`flow <이름>` 다음 줄부터 더 들여 써서 연결을 적습니다.", at)
            f = Flow(name, at, lines=[])
            o.add(f)
            flow = (f, indent)
            blanks = 0
        elif word == "group":
            m2 = re.match(rf"^({IDENT})\s*\{{([^}}]*)\}}\s*(?:=\s*(.+))?$", rest)
            if not m2:
                raise OrchestrationError('`group <이름> { 노드, … } = "프리 프롬프트"` 형식으로 쓰세요 (프롬프트는 생략 가능).', at)
            pre = _string_prefix(m2.group(3).strip(), at, "프리 프롬프트")[0] if m2.group(3) else ""
            members = [n for n in re.split(r"[\s,]+", m2.group(2)) if n]
            o.add(Group(name, at, members, pre, raw=text.rstrip()))
        elif word == "cache":
            m2 = re.match(rf"^({IDENT})\s*=\s*(.+)$", rest)
            if not m2:
                raise OrchestrationError('`cache <이름> = "프롬프트"` 또는 `cache <이름> = file "경로"` 형식으로 쓰세요.', at)
            src = _source(m2.group(2), at, "캐시 프롬프트")
            if "value" in src and not isinstance(src["value"], str):
                raise OrchestrationError("캐시 프롬프트는 문자열이나 파일이어야 합니다.", at)
            o.add(Cache(name, at, src, raw=text.rstrip()))
        else:
            raise OrchestrationError(
                f"`{word}`: 오케스트레이션 안에는 {', '.join(NODE_KINDS)}, flow, group, cache, layout만 씁니다.", at)
    while o.items and isinstance(o.items[-1], str) and not o.items[-1].strip():
        o.items.pop()
    o.validate()
    return o


def parse_source(source):
    """All orchestration blocks of a ``.orch`` source by name (the first error raises)."""
    out = {}
    for line, header, body in split_blocks(source):
        o = parse_block(line, header, body)
        if o.name in out:
            raise OrchestrationError(f"오케스트레이션 `{o.name}`이 이미 있습니다.", line)
        out[o.name] = o
    return out


def block_ranges(source):
    """``{name: (first line, last line)}`` of each block (trailing blank lines excluded)."""
    out = {}
    for line, header, body in split_blocks(source):
        m = re.match(rf"^orchestration\s+({IDENT})", header)
        end = max([line] + [at for at, text in body if text.strip()])
        if m:
            out[m.group(1)] = (line, end)
    return out


# --------------------------------------------------------------------------- plans and JSON

def conditional(flow):
    """Nodes that sit behind a route/mux exit: they run only when one of those branch connections is live."""
    cond = set()
    for n in topo(flow):
        if any(p is not None or a in cond for a, p, _ in flow.incoming(n)):
            cond.add(n)
    return cond


def plan(o, flow, detail=False):
    """Nodes of a flow with the stage each can start at; ``when`` names the route outputs it hangs on."""
    stage = {}
    for n in topo(flow):
        stage[n] = 1 + max([stage[a] for a, _, _ in flow.incoming(n)], default=0)
    steps = []
    for n in sorted(flow.nodes(), key=lambda n: (stage[n], flow.nodes().index(n))):
        node = o.nodes[n]
        step = {"stage": stage[n], "node": n, "kind": node.kind, "performer": "agent" if node.by_agent else "server",
                "after": [f"{a}.{p}" if p else a for a, p, _ in flow.incoming(n)], "executor": node.executor_text()}
        if node.ports:
            step["outputs"] = {p: [b for a, q, b in flow.outgoing(n) if q == p] for p in node.ports}
        if detail:
            pre = [g.preprompt for g in o.groups_of(n) if g.preprompt]
            if pre:
                step["preprompts"] = pre
        steps.append(step)
    return steps


def flow_json(o, f):
    return {"name": f.name, "line": f.line, "nodes": f.nodes(),
            "edges": [{"from": a, "port": p, "to": b} for a, p, b in f.edges], "plan": plan(o, f)}


def to_json(o):
    return {
        "name": o.name, "line": o.line,
        "nodes": [n.to_json(o) for n in o.nodes.values()],
        "flows": [flow_json(o, f) for f in o.flows.values()],
        "groups": [{"name": g.name, "line": g.line, "members": g.members, "preprompt": g.preprompt} for g in o.groups.values()],
        "caches": [{"name": c.name, "line": c.line, "source": c.source.get("file") or preview(c.source.get("value"))}
                   for c in o.caches.values()],
        "layout": o.layout,
    }


# --------------------------------------------------------------------------- server-side node execution

MIME = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif", "webp": "image/webp",
        "mp3": "audio/mpeg", "wav": "audio/wav", "ogg": "audio/ogg", "m4a": "audio/mp4", "flac": "audio/flac",
        "pdf": "application/pdf", "csv": "text/csv", "txt": "text/plain", "md": "text/markdown", "json": "application/json"}


def media_ref(path, media):
    """A multimodal value: a reference to a workspace file (loaded when shown to the agent or the user)."""
    ext = path.rsplit(".", 1)[-1].lower() if "." in path else ""
    return {"$media": media if media != "json" else "file", "path": path, "mime": MIME.get(ext, "application/octet-stream")}


def select(value, expr):
    """``input``, ``input.a.b``, ``input[0]`` against a JSON value."""
    cur = value
    for key, index in re.findall(r"\.([A-Za-z_][A-Za-z0-9_]*)|\[(\d+)\]", expr[len("input"):]):
        if key:
            if not isinstance(cur, dict) or key not in cur:
                raise OrchestrationError(f"`{expr}`: 입력에 `{key}` 필드가 없습니다.")
            cur = cur[key]
        else:
            i = int(index)
            if not isinstance(cur, list) or i >= len(cur):
                raise OrchestrationError(f"`{expr}`: 입력에 {i}번째 원소가 없습니다.")
            cur = cur[i]
    return cur


def preview(value):
    text = json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= PREVIEW_CHARS else text[:PREVIEW_CHARS - 1] + "…"


def route_choice(node, value, out):
    """A route decision — a port name or ``{"port"|"tag", "value"}`` — as ``(port, value)``."""
    if isinstance(out, str):
        port, inner = out, value
    elif isinstance(out, dict) and ("port" in out or "tag" in out):
        port, inner = out.get("port", out.get("tag")), out.get("value", value)
    else:
        raise OrchestrationError(f"`{node.name}`는 출구 이름이나 {{port, value}}를 돌려줘야 합니다: {preview(out)}")
    if port not in node.ports:
        raise OrchestrationError(f"`{node.name}`에 없는 출구 `{port}`입니다 ({', '.join(node.ports)} 중 하나).")
    return port, inner


def python_runner_code(path, function, value):
    payload = base64.b64encode(json.dumps(value).encode()).decode()
    return (
        "import base64, importlib.util, json, os, sys\n"
        "os.chdir('/workspace')\n"
        f"_p = '/workspace' + {path!r}\n"
        "sys.path.insert(0, os.path.dirname(_p))\n"
        "_s = importlib.util.spec_from_file_location('qnb_orchestration_function', _p)\n"
        "_m = importlib.util.module_from_spec(_s)\n"
        "_s.loader.exec_module(_m)\n"
        f"_v = json.loads(base64.b64decode({payload!r}))\n"
        f"_r = getattr(_m, {function!r})(_v)\n"
        "print('QNBORCH:' + base64.b64encode(json.dumps(_r, default=str).encode()).decode())\n"
    )


class Executor:
    """Runs the server's nodes (function, tool, Python routes) as the calling user."""

    def __init__(self, call_tool=None, call_python=None):
        self.call_tool, self.call_python = call_tool, call_python
        self.close = lambda: None

    def run(self, node, value):
        if node.python:
            if self.call_python is None:
                raise OrchestrationError("이 환경에서는 워크스페이스 Python 함수를 실행할 수 없습니다.")
            out = self.call_python(node.python["path"], node.python["function"], value)
        elif node.kind == "tool":
            if self.call_tool is None:
                raise OrchestrationError("이 환경에서는 MCP 도구를 호출할 수 없습니다.")
            ex = node.tool
            if ex["tool"] in EXCLUDED_TOOLS:
                raise OrchestrationError(f"`{ex['tool']}`은 기다리는 도구라 오케스트레이션에서 쓸 수 없습니다.")
            if ex["args"] is None:
                if not isinstance(value, dict):
                    raise OrchestrationError("인자를 지정하지 않은 도구에는 JSON 객체가 들어와야 합니다.")
                args = value
            else:
                args = {k: (select(value, v["input"]) if "input" in v else v["value"]) for k, v in ex["args"].items()}
            out = self.call_tool(ex["tool"], args)
        else:
            raise OrchestrationError(f"`{node.name}`은 서버가 실행하는 노드가 아닙니다.")
        if len(json.dumps(out, ensure_ascii=False, default=str).encode()) > MAX_VALUE_BYTES:
            raise OrchestrationError(f"`{node.name}`의 결과가 {MAX_VALUE_BYTES // 1024} KiB를 넘습니다.")
        return out


def qnb_executor(workspace, actor):
    """An :class:`Executor` that calls this workspace's MCP tools and runs Python in its VM."""
    import uuid

    from . import mcp_server, runtime

    session_id = f"orch-{uuid.uuid4().hex[:16]}"
    opened = []
    seq = iter(range(1, 1 << 30))

    def call_tool(name, args):
        if not opened:
            mcp_server.hub.ensure_session(session_id, workspace, actor)
            opened.append(True)
        req = {"jsonrpc": "2.0", "id": next(seq), "method": "tools/call", "params": {"name": name, "arguments": args}}
        resp, _ = mcp_server.handle_jsonrpc_payload(req, workspace, actor, mcp_session_id=session_id)
        if "error" in resp:
            raise OrchestrationError(resp["error"].get("message", "MCP 오류"))
        result = resp["result"]
        text = "".join(c.get("text", "") for c in result.get("content", []) if c.get("type") == "text")
        try:
            value = json.loads(text)
        except json.JSONDecodeError:
            value = text
        if result.get("isError"):
            raise OrchestrationError(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False))
        return value

    def call_python(path, function, value):
        code = python_runner_code(path, function, value)
        runtime.configure_disk(workspace["vm_id"])
        res = runtime.vm(workspace["vm_id"], {"language": "python", "code": code, "stateless": True})
        output = res.get("output") or ""
        marker = [ln for ln in output.splitlines() if ln.startswith("QNBORCH:")]
        if res.get("exitCode") != 0 or not marker:
            tail = "\n".join(output.strip().splitlines()[-6:]) or res.get("error") or "출력 없음"
            raise OrchestrationError(f"`{path}:{function}` 실행 실패\n{tail}")
        return json.loads(base64.b64decode(marker[-1][len("QNBORCH:"):]))

    ex = Executor(call_tool, call_python)
    ex.close = lambda: mcp_server.hub.close_session(session_id) if opened else None
    return ex
