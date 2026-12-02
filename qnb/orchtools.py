"""Orchestrations for a CLI agent: each flow is an MCP tool whose description is its plan.

Every flow of a valid ``orchestration`` block in a ``.orch`` file is the tool
``orch_<orchestration>_<flow>`` and every function node is the built-in tool
``orch_<orchestration>_<function>``. A flow tool's description lists its nodes stage by stage (★ = the
agent does it); ``mode: "plan"`` returns the plan with each node's instruction, and the default starts an
agent-driven run (:mod:`qnb.orchrun`). No model API is called by QNB.

:func:`edit_source` applies graph edits (nodes, connections, flows, groups, cache prompts, layout); the
graph editor in the browser and ``qnb_orchestration_edit`` both use it. Registered blocks live in the
``orchestration_tools`` table and connected clients get ``notifications/tools/list_changed``.
"""
from __future__ import annotations

import contextvars
import hashlib
import json
import re

from . import orchestration as orch
from .runtime import RequestError

PREFIX = "orch_"
MAX_DEPTH = 4
EXT = ".orch"
_STACK = contextvars.ContextVar("qnb_orchestration_stack", default=())


# --------------------------------------------------------------------------- blocks in a source

def blocks_of(source):
    """``{name: (first line, block text)}`` for each orchestration block of a source."""
    lines = source.replace("\r\n", "\n").split("\n")
    return {name: (a, "\n".join(lines[a - 1:b])) for name, (a, b) in orch.block_ranges(source).items()}


def check_block(text, line=1):
    """Parse one block (its own text); errors carry the line in the file."""
    try:
        found = orch.parse_source(text)
    except orch.OrchestrationError as exc:
        raise orch.OrchestrationError(str(exc), (exc.line or 1) + line - 1) from None
    o = next(iter(found.values()))
    _shift(o, line - 1)
    return o


def _shift(o, by):
    if not by:
        return
    o.line += by
    for it in list(o.nodes.values()) + list(o.flows.values()) + list(o.groups.values()) + list(o.caches.values()):
        it.line += by


def parse_file(source):
    """``(orchestrations, errors)``; a block with an error is reported and left out."""
    try:
        found = blocks_of(source)
    except orch.OrchestrationError as exc:
        return {}, [{"line": exc.line, "error": str(exc)}]
    good, errors = {}, []
    for name, (line, text) in found.items():
        try:
            good[name] = check_block(text, line)
        except orch.OrchestrationError as exc:
            errors.append({"orchestration": name, "line": exc.line, "error": str(exc)})
    return good, errors


# --------------------------------------------------------------------------- registry

def sync_file(owner_id, path, source, account_id=None):
    """Publish the file's valid orchestrations; keep the last good version of the ones with errors.

    Returns ``{"tools": [...], "errors": [...]}`` for this file."""
    from . import store

    try:
        found = blocks_of(source)
    except orch.OrchestrationError as exc:
        return {"tools": [t for t in file_tools(owner_id, path)], "errors": [{"line": exc.line, "error": str(exc)}]}
    good, errors = {}, []
    for name, (line, text) in found.items():
        try:
            check_block(text, line)
            good[name] = (line, text)
        except orch.OrchestrationError as exc:
            errors.append({"orchestration": name, "line": exc.line, "error": str(exc)})
    if store.sync_orchestration_tools(owner_id, path, good, set(found), account_id):
        notify(owner_id)
    return {"tools": file_tools(owner_id, path), "errors": errors}


def file_tools(owner_id, path):
    return [{"tool": t["name"], "orchestration": t["orchestration"], "flow": t["flow"], "function": bool(t.get("function"))}
            for t in tools_for_owner(owner_id) if t["path"] == path]


def notify(owner_id):
    from . import mcp_server
    mcp_server.hub.notify_tools_changed(owner_id)


def _tool_name(orch_name, item, path, taken):
    base = re.sub(r"[^A-Za-z0-9_-]", "_", f"{PREFIX}{orch_name}_{item}")[:64]
    name = base
    if name in taken:
        name = f"{base[:59]}_{hashlib.sha1(path.encode()).hexdigest()[:4]}"
    taken.add(name)
    return name


def registered(owner_id):
    """``[(path, Orchestration, row)]`` for the registered blocks that are still valid."""
    from . import store

    out = []
    for row in store.list_orchestration_tools(owner_id):
        try:
            out.append((row["path"], check_block(row["source"], row["line"]), row))
        except orch.OrchestrationError:
            continue
    return out


def tools_for_owner(owner_id):
    taken, tools = set(), []
    for path, o, row in registered(owner_id):
        base = {"path": path, "orchestration": o.name, "orch": o, "line": row["line"], "source": row["source"]}
        for flow in o.flows.values():
            tools.append(dict(base, name=_tool_name(o.name, flow.name, path, taken), flow=flow.name))
        for n in o.nodes.values():
            if n.kind == "function":
                tools.append(dict(base, name=_tool_name(o.name, n.name, path, taken), flow=n.name, function=True))
    return tools


def mcp_tool_defs(owner_id):
    return [_definition(t) for t in tools_for_owner(owner_id)]


def find(owner_id, name):
    return next((t for t in tools_for_owner(owner_id) if t["name"] == name), None)


MEDIA_SCHEMA = {
    "text": {"type": "string"},
    "json": {},
}


def _input_schema(node):
    if node.media in MEDIA_SCHEMA:
        return dict(MEDIA_SCHEMA[node.media], description=f"입력 노드 {node.name} ({node.media})")
    return {"description": f"입력 노드 {node.name} ({node.media}): 워크스페이스 파일 경로 또는 {{\"$media\", \"path\"}}"}


def plan_lines(o, f):
    lines = []
    for s in orch.plan(o, f):
        mark = "★" if s["performer"] == "agent" else " "
        after = f" ← {', '.join(s['after'])}" if s["after"] else ""
        outs = ""
        if s.get("outputs"):
            outs = "  ⎇ " + " | ".join(f"{p}: {', '.join(t) or '(끝)'}" for p, t in s["outputs"].items())
        ex = s["executor"] if len(s["executor"]) <= 70 else s["executor"][:69] + "…"
        lines.append(f"  {s['stage']}.{mark}{s['kind']} {s['node']}{after}  [{ex}]{outs}")
    return lines


PROTOCOL = (
    "실행 규칙:\n"
    "1) 계획을 읽고 혼자 흉내 내지 말고, 반드시 도구를 mode=\"run\"으로 불러 실행을 시작하세요. 진행 상태는 서버가 관리합니다.\n"
    "2) 응답의 status가 \"waiting\"이면 steps의 각 단계를 instruction대로 직접 수행하고(입력은 step.input), 각 step의 "
    "example 형식에 결과를 채워 qnb_orchestration_step {run_id, results}로 보내세요. steps에 없는 노드는 수행하지 마세요: "
    "function·tool·input·output 노드는 서버가 실행하고, 고르지 않은 출구 뒤의 노드는 건너뜁니다.\n"
    "3) status가 \"done\"이 될 때까지 2)를 반복하세요. 단계 사이에 사용자에게 묻거나 멈추지 마세요(지시가 요구할 때만 예외).\n"
    "4) 끝나면 display 항목을 사용자에게 그대로 보여 주세요. output이 최종 결과입니다. status가 \"error\"면 error를 알리세요.\n"
    "도구 목록이 오래되어 이 도구가 없거나 계획이 파일과 다르면 qnb_orchestration_run {path, orchestration, flow, …}으로 "
    "최신 파일을 바로 실행하세요."
)


def _definition(t):
    o = t["orch"]
    if t.get("function"):
        n = o.nodes[t["flow"]]
        return {
            "name": t["name"], "title": f"{o.name}.{n.name}",
            "description": (f"오케스트레이션 {o.name}의 함수 노드 {n.name} = {n.executor_text()} ({t['path']}:{n.line}). "
                            "워크스페이스 VM에서 Python 함수를 실행하는 내장 도구입니다. 오케스트레이션을 실행하는 중에는 "
                            "부르지 마세요: function 노드는 서버가 알아서 실행합니다. 함수만 따로 시험할 때 쓰세요."),
            "inputSchema": {"type": "object", "properties": {"input": {"description": "함수에 넘길 JSON 값"}}},
        }
    f = o.flows[t["flow"]]
    nodes = [o.nodes[n] for n in f.nodes()]
    lines = [
        f"에이전트 오케스트레이션 {o.name}의 플로 {f.name}을 실행합니다 ({t['path']}:{f.line}).",
        "참고용 계획 (단계 번호가 같은 노드는 병렬, ★는 당신이 수행할 노드, ⎇는 고른 출구로만 이어짐):",
        *plan_lines(o, f),
        PROTOCOL,
        'mode="plan"이면 실행하지 않고 각 노드의 지시까지 담은 계획만 돌려줍니다.',
    ]
    props = {
        "mode": {"type": "string", "enum": ["run", "plan"], "default": "run", "description": "run: 실행 · plan: 계획만"},
        "cache_prompt": {"type": "string", "description": "이 세션에서만 쓰고 버리는 프롬프트 (파일에 저장되지 않음)"},
    }
    entries = [n for n in f.nodes() if not f.incoming(n) and o.nodes[n].kind != "input"]
    if entries:
        props["input"] = {"description": f"시작 노드({', '.join(entries)})에 들어갈 값"}
    inputs = [n for n in nodes if n.kind == "input"]
    required = []
    if inputs:
        props["inputs"] = {"type": "object", "description": "입력 노드 값 (기본값이 있는 노드는 생략 가능)",
                           "properties": {n.name: _input_schema(n) for n in inputs},
                           "required": [n.name for n in inputs if n.default is None]}
        if any(n.default is None for n in inputs):
            required.append("inputs")
    return {"name": t["name"], "title": f"{o.name}.{f.name}", "description": "\n".join(lines),
            "inputSchema": {"type": "object", "properties": props, "required": required}}


# --------------------------------------------------------------------------- running

def _guard(label):
    stack = _STACK.get()
    if label in stack:
        raise RequestError(f"오케스트레이션 도구 `{label}`가 자기 자신을 다시 부릅니다: {' → '.join(stack + (label,))}")
    if len(stack) >= MAX_DEPTH:
        raise RequestError(f"오케스트레이션 도구는 {MAX_DEPTH}단계까지만 서로 부를 수 있습니다.")
    return _STACK.set(stack + (label,))


def call_flow_tool(workspace, actor, name, args, mcp_session_id, executor=None):
    """``tools/call`` for an ``orch_*`` tool. Returns (payload, is_error)."""
    from . import orchrun

    t = find(workspace["owner_id"], name)
    if t is None:
        raise RequestError(f"오케스트레이션 도구 `{name}`이 없습니다. 파일을 다시 등록했거나 이름이 바뀌었을 수 있습니다.", 404)
    o = t["orch"]
    token = _guard(name)
    try:
        if t.get("function"):
            ex = executor or orch.qnb_executor(workspace, actor)
            try:
                out = ex.run(o.nodes[t["flow"]], args.get("input"))
                return {"tool": name, "ok": True, "output": out}, False
            except orch.OrchestrationError as exc:
                return {"tool": name, "ok": False, "error": str(exc)}, True
            finally:
                if executor is None:
                    ex.close()
        f = o.flows[t["flow"]]
        head = {"tool": name, "path": t["path"], "orchestration": o.name, "flow": f.name}
        if args.get("mode") == "plan":
            return dict(head, plan=orch.plan(o, f, detail=True),
                        instructions={n: o.nodes[n].prompt for n in f.nodes() if o.nodes[n].prompt},
                        groups=[{"name": g.name, "members": g.members, "preprompt": g.preprompt} for g in o.groups.values()],
                        caches=[c.name for c in o.caches.values()]), False
        inputs = dict(args.get("inputs") or {})
        res = orchrun.start(workspace, actor, mcp_session_id, path=t["path"], line=t["line"], source=t["source"],
                            orch_name=o.name, flow=f.name, value=args.get("input"), inputs=inputs,
                            cache_prompt=args.get("cache_prompt"), executor=executor)
        return dict(head, **res), res.get("status") == "error"
    finally:
        _STACK.reset(token)


# --------------------------------------------------------------------------- editing

OPS = ["add_node", "update_node", "remove_node", "add_edge", "remove_edge", "add_flow", "set_flow", "remove_flow",
       "add_group", "update_group", "remove_group", "add_cache", "remove_cache", "rename", "set_layout"]


def _ident(value, what):
    if not isinstance(value, str) or not re.match(rf"^{orch.IDENT}$", value):
        raise RequestError(f"{what} 이름 `{value}`이 올바르지 않습니다 (영문자·숫자·_).")
    if value in orch.RESERVED:
        raise RequestError(f"`{value}`은 예약어라 이름으로 쓸 수 없습니다.")
    return value


def _fresh(o, name, what):
    _ident(name, what)
    if name in o.names():
        raise RequestError(f"`{name}`은 이미 쓰인 이름입니다.")
    return name


def _node_from_op(o, op, name, base=None):
    """A node declaration from an operation's fields (``base`` supplies what an update leaves out)."""
    kind = op.get("kind") or (base.kind if base else None)
    if kind not in orch.NODE_KINDS:
        raise RequestError(f"노드 종류는 {', '.join(orch.NODE_KINDS)} 중 하나입니다.")
    get = lambda key, default=None: op[key] if key in op else default
    if kind == "input":
        media = get("media", base.media if base and base.kind == "input" else "text")
        if "file" in op and op["file"]:
            default = f' = file {json.dumps(op["file"], ensure_ascii=False)}'
        elif "value" in op and op["value"] is not None:
            default = f" = {json.dumps(op['value'], ensure_ascii=False)}"
        elif ("file" in op or "value" in op) or not base or base.kind != "input" or not base.default:
            default = ""
        else:
            d = base.default
            default = f' = file {json.dumps(d["file"], ensure_ascii=False)}' if "file" in d else f" = {json.dumps(d['value'], ensure_ascii=False)}"
        text = f"input {name} : {media}{default}"
    elif kind == "output":
        text = f"output {name} : {get('format', base.format if base and base.kind == 'output' else 'markdown')}"
    elif kind == "function":
        py = get("python", base.executor_text()[len("python "):] if base and base.python else None)
        if not py:
            raise RequestError("함수 노드에는 `python`(예: agents/support.py:sign)이 필요합니다.")
        text = f"function {name} = python {py.removeprefix('python ').strip()}"
    elif kind == "tool":
        tool = get("tool", base.tool["text"] if base and base.kind == "tool" else None)
        if not tool:
            raise RequestError("도구 노드에는 `tool`(예: qnb_list_files(path = input))이 필요합니다.")
        text = f"tool {name} = {tool}"
    else:
        prompt = get("prompt", base.prompt if base and base.kind in orch.AGENT_KINDS else "")
        head = json.dumps(prompt or "", ensure_ascii=False)
        if kind == "route" and (op.get("python") or (base and base.python and "prompt" not in op and "python" not in op)):
            py = op.get("python") or base.executor_text()[len("python "):]
            head = f"python {py.removeprefix('python ').strip()}"
        text = f"{kind} {name} = {head}"
        if kind in ("route", "mux"):
            ports = get("ports", base.ports if base and base.ports else ["yes", "no"])
            if isinstance(ports, str):
                ports = [p.strip() for p in ports.split(",") if p.strip()]
            text += f" -> {', '.join(ports)}"
    try:
        node = orch.parse_node(kind, text[len(kind) + 1:], base.line if base else 0)
    except orch.OrchestrationError as exc:
        raise RequestError(str(exc), 422) from None
    return node


def _edges_of(op, flow_name):
    edges = op.get("edges")
    if not isinstance(edges, list):
        raise RequestError(f"플로 `{flow_name}`의 `edges`에 [\"a -> b\", …] 목록이 필요합니다.")
    out = []
    for e in edges:
        try:
            if isinstance(e, dict):
                found = [(e.get("from"), e.get("port") or None, e.get("to"))]
            else:
                found = orch.parse_edges(str(e), 0)
        except orch.OrchestrationError as exc:
            raise RequestError(str(exc), 422) from None
        for x in found:
            if x not in out:
                out.append(x)
    return out


def _rename(o, old, new):
    if old in o.nodes:
        node = o.nodes.pop(old)
        node.name = new
        node.raw = None
        o.nodes[new] = node
        for f in o.flows.values():
            if any(old in (a, b) for a, _, b in f.edges):
                f.edges = [(new if a == old else a, p, new if b == old else b) for a, p, b in f.edges]
                f.lines = None
        for g in o.groups.values():
            if old in g.members:
                g.members = [new if m == old else m for m in g.members]
                g.raw = None
        if old in o.layout:
            o.layout = {(new if k == old else k): v for k, v in o.layout.items()}
        return "노드"
    for table, what in ((o.flows, "플로"), (o.groups, "그룹"), (o.caches, "캐시 프롬프트")):
        if old in table:
            item = table.pop(old)
            item.name = new
            if hasattr(item, "raw"):
                item.raw = None
            if isinstance(item, orch.Flow):
                item.lines = item.lines  # body unchanged
            table[new] = item
            return what
    raise RequestError(f"`{old}`이 없습니다.", 404)


def apply_op(o, op):
    if not isinstance(op, dict) or op.get("op") not in OPS:
        raise RequestError(f"op는 {', '.join(OPS)} 중 하나입니다.")
    kind = op["op"]
    name = op.get("name")
    if kind == "add_node":
        _fresh(o, name, "노드")
        o.add(_node_from_op(o, op, name))
        if isinstance(op.get("position"), list) and len(op["position"]) == 2:
            o.layout[name] = [float(op["position"][0]), float(op["position"][1])]
        return f"노드 {op.get('kind')} {name} 추가"
    if kind == "update_node":
        base = o.nodes.get(name)
        if base is None:
            raise RequestError(f"노드 `{name}`이 없습니다.", 404)
        new_name = op.get("new_name") or name
        if new_name != name:
            _fresh(o, new_name, "노드")
            _rename(o, name, new_name)
        node = _node_from_op(o, op, new_name, base)
        node.line = base.line
        o.items[o.items.index(base)] = node
        o.nodes[new_name] = node
        dropped = 0
        for f in o.flows.values():
            # connections that no longer fit the node: outputs it lost, or anything into an input node
            kept = []
            for a, p, b in f.edges:
                if a == new_name and node.ports and p not in node.ports:
                    if p is None:
                        p = node.ports[0]
                    else:
                        dropped += 1
                        continue
                if a == new_name and not node.ports and p is not None:
                    p = None
                if b == new_name and node.kind == "input":
                    dropped += 1
                    continue
                if (a, p, b) not in kept:
                    kept.append((a, p, b))
            if kept != f.edges:
                f.edges, f.lines = kept, None
        for f in [f for f in o.flows.values() if not f.edges]:
            o.remove(f)
        return f"노드 {new_name} 수정" + (f" (맞지 않는 연결 {dropped}개 삭제)" if dropped else "")
    if kind == "remove_node":
        node = o.nodes.get(name)
        if node is None:
            raise RequestError(f"노드 `{name}`이 없습니다.", 404)
        o.remove(node)
        for f in o.flows.values():
            if any(name in (a, b) for a, _, b in f.edges):
                f.edges = [e for e in f.edges if name not in (e[0], e[2])]
                f.lines = None
        for g in o.groups.values():
            if name in g.members:
                g.members.remove(name)
                g.raw = None
        o.layout.pop(name, None)
        empty = [f for f in o.flows.values() if not f.edges]
        for f in empty:
            o.remove(f)
        return f"노드 {name} 삭제" + (f" (빈 플로 {', '.join(f.name for f in empty)} 함께 삭제)" if empty else "")
    if kind in ("add_edge", "remove_edge"):
        flow_name = op.get("flow")
        f = o.flows.get(flow_name)
        if f is None:
            if kind == "remove_edge":
                raise RequestError(f"플로 `{flow_name}`이 없습니다.", 404)
            _fresh(o, flow_name, "플로")
            f = orch.Flow(flow_name, 0, lines=None)
            o.add(f)
        edges = _edges_of({"edges": [op.get("edge")] if op.get("edge") else
                           [{"from": op.get("from"), "port": op.get("port"), "to": op.get("to")}]}, flow_name)
        for e in edges:
            if kind == "add_edge" and e not in f.edges:
                f.edges.append(e)
            elif kind == "remove_edge":
                if e not in f.edges:
                    raise RequestError(f"플로 `{flow_name}`에 연결 `{e[0]}{'.' + e[1] if e[1] else ''} -> {e[2]}`이 없습니다.", 404)
                f.edges.remove(e)
        f.lines = None
        if not f.edges:
            o.remove(f)
            return f"플로 {flow_name}의 마지막 연결을 지워 플로도 삭제"
        return f"플로 {flow_name} 연결 {'추가' if kind == 'add_edge' else '삭제'}"
    if kind in ("add_flow", "set_flow"):
        if kind == "add_flow":
            _fresh(o, name, "플로")
            f = orch.Flow(name, 0, lines=None)
            o.add(f)
        else:
            f = o.flows.get(name)
            if f is None:
                raise RequestError(f"플로 `{name}`이 없습니다.", 404)
        f.edges = _edges_of(op, name)
        f.lines = None
        return f"플로 {name} {'추가' if kind == 'add_flow' else '연결 교체'} ({len(f.edges)}개 연결)"
    if kind in ("remove_flow", "remove_group", "remove_cache"):
        table = {"remove_flow": o.flows, "remove_group": o.groups, "remove_cache": o.caches}[kind]
        if name not in table:
            raise RequestError(f"`{name}`이 없습니다.", 404)
        o.remove(table[name])
        return f"{name} 삭제"
    if kind in ("add_group", "update_group"):
        members = op.get("members")
        if kind == "add_group":
            _fresh(o, name, "그룹")
            o.add(orch.Group(name, 0, members or [], op.get("preprompt") or ""))
        else:
            g = o.groups.get(name)
            if g is None:
                raise RequestError(f"그룹 `{name}`이 없습니다.", 404)
            if members is not None:
                g.members = list(members)
            if "preprompt" in op:
                g.preprompt = op["preprompt"] or ""
            g.raw = None
            if op.get("new_name") and op["new_name"] != name:
                _fresh(o, op["new_name"], "그룹")
                _rename(o, name, op["new_name"])
        return f"그룹 {name} {'추가' if kind == 'add_group' else '수정'}"
    if kind == "add_cache":
        _fresh(o, name, "캐시 프롬프트")
        if op.get("file"):
            src = {"file": "/" + str(op["file"]).lstrip("/")}
        elif isinstance(op.get("text"), str) and op["text"].strip():
            src = {"value": op["text"]}
        else:
            raise RequestError("캐시 프롬프트에는 `text` 또는 `file`이 필요합니다.")
        o.add(orch.Cache(name, 0, src))
        return f"캐시 프롬프트 {name} 추가"
    if kind == "rename":
        new = op.get("new_name")
        _fresh(o, new, "새")
        what = _rename(o, name, new)
        return f"{what} {name} → {new}"
    if kind == "set_layout":
        pos = op.get("positions")
        if not isinstance(pos, dict):
            raise RequestError("`positions`에 {노드: [x, y]}가 필요합니다.")
        for n, xy in pos.items():
            if n in o.nodes and isinstance(xy, (list, tuple)) and len(xy) == 2:
                o.layout[n] = [float(xy[0]), float(xy[1])]
        return "배치 저장"
    raise RequestError(f"알 수 없는 op `{kind}`입니다.")


def edit_source(source, name, operations):
    """Apply graph edits to block ``name`` of ``source`` (created when missing).

    Returns ``(new source, orchestration, notes)``; nothing changes unless the result is valid."""
    if not isinstance(operations, list) or not operations:
        raise RequestError("`operations` 목록이 필요합니다.")
    _ident(name, "오케스트레이션")
    source = (source or "").replace("\r\n", "\n")
    try:
        ranges = orch.block_ranges(source)
    except orch.OrchestrationError as exc:
        raise RequestError(f"{exc.line}행: {exc}", 422) from None
    lines = source.split("\n")
    if name in ranges:
        a, b = ranges[name]
        try:
            o = check_block("\n".join(lines[a - 1:b]), 1)
        except orch.OrchestrationError as exc:
            raise RequestError(f"{exc.line + a - 1 if exc.line else a}행: {exc} — 먼저 파일에서 고치세요.", 409) from None
    else:
        o, a, b = orch.Orchestration(name, 1), None, None
    notes = [apply_op(o, op) for op in operations]
    block = o.render()
    if a is None:
        while lines and not lines[-1].strip():
            lines.pop()
        prefix = "\n".join(lines) + ("\n\n" if lines else "")
        new_source, at = prefix + block + "\n", prefix.count("\n") + 1
    else:
        new_source, at = "\n".join(lines[:a - 1] + block.split("\n") + lines[b:]), a
    try:
        checked = check_block(block, at)
    except orch.OrchestrationError as exc:
        raise RequestError(f"{exc.line}행: {exc}" if exc.line else str(exc), 422) from None
    return new_source, checked, notes


# --------------------------------------------------------------------------- MCP tools for authoring

OP_SCHEMA = {
    "type": "object",
    "properties": {
        "op": {"type": "string", "enum": OPS},
        "name": {"type": "string", "description": "노드·플로·그룹·캐시 이름"},
        "new_name": {"type": "string"},
        "kind": {"type": "string", "enum": list(orch.NODE_KINDS),
                 "description": "add_node/update_node: prompt·route·mux·database·web(당신이 수행), function(Python), "
                                "tool(QNB MCP 도구), input, output"},
        "prompt": {"type": "string", "description": "prompt·route·mux·database·web 노드의 지시"},
        "ports": {"type": "array", "items": {"type": "string"}, "description": "route·mux의 출구 이름 (둘 이상)"},
        "python": {"type": "string", "description": "function 노드 또는 함수로 고르는 route: `파일.py:함수`"},
        "tool": {"type": "string", "description": "tool 노드: `qnb_도구(인자 = input, 인자2 = \"값\")`"},
        "media": {"type": "string", "enum": list(orch.MEDIA), "description": "input 노드의 종류"},
        "file": {"type": "string", "description": "input 노드 기본값·캐시 프롬프트의 워크스페이스 파일"},
        "value": {"description": "input 노드의 기본값 (JSON)"},
        "format": {"type": "string", "enum": list(orch.OUTPUT_FORMATS), "description": "output 노드 형식"},
        "flow": {"type": "string", "description": "add_edge/remove_edge: 플로 이름 (없으면 add_edge가 만듦)"},
        "from": {"type": "string"}, "port": {"type": "string"}, "to": {"type": "string"},
        "edge": {"type": "string", "description": "연결을 한 줄로: `a -> b`, `triage.bug -> diagnose`"},
        "edges": {"type": "array", "items": {"type": "string"},
                  "description": "add_flow/set_flow: [\"ticket -> triage\", \"triage.bug -> diagnose -> sign\", \"a, b -> c\"]"},
        "members": {"type": "array", "items": {"type": "string"}, "description": "그룹에 넣을 노드"},
        "preprompt": {"type": "string", "description": "그룹 안 에이전트 노드에 붙는 프리 프롬프트 (빈 문자열이면 시각화용)"},
        "text": {"type": "string", "description": "add_cache: 캐시 프롬프트 내용"},
        "positions": {"type": "object", "description": "set_layout: {노드: [x, y]}"},
    },
    "required": ["op"],
}

AUTHORING_TOOLS = [
    {
        "name": "qnb_orchestrations",
        "description": (
            "에이전트 오케스트레이션 목록. 오케스트레이션은 .orch 파일의 노드 그래프이고, 각 플로가 MCP 도구 "
            "`orch_<오케스트레이션>_<플로>`입니다. prompt·route·mux·database·web 노드는 당신이 수행하고 function·tool·"
            "input·output은 서버가 합니다. path를 주면 그 .orch 파일을 지금 읽어 등록을 갱신하고 오류까지 돌려줍니다. "
            "실행은 orch_ 도구나 qnb_orchestration_run으로 합니다."),
        "inputSchema": {"type": "object", "properties": {"path": {"type": "string", "description": ".orch 파일 경로"}}},
    },
    {
        "name": "qnb_orchestration_edit",
        "description": (
            "오케스트레이션 그래프를 편집합니다: 노드(add_node/update_node/remove_node — 지우면 연결도 지움), 연결(add_edge/"
            "remove_edge — `a -> b`, route·mux는 `노드.출구 -> b`), 플로(add_flow/set_flow: edges 목록, remove_flow), "
            "그룹(add_group/update_group: members + preprompt), 캐시 프롬프트(add_cache/remove_cache), rename(쓰이는 곳 모두), "
            "set_layout(그래프 편집기 배치). 결과가 올바를 때만 .orch 파일에 반영되고(협업 편집기에 즉시 보임) 도구 목록이 "
            "갱신됩니다. 블록·파일이 없으면 만듭니다."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": ".orch 파일 경로"},
                "orchestration": {"type": "string", "description": "오케스트레이션 이름"},
                "operations": {"type": "array", "items": OP_SCHEMA},
                "dry_run": {"type": "boolean", "description": "true면 파일을 바꾸지 않고 결과만 보여 줍니다"},
            },
            "required": ["path", "orchestration", "operations"],
        },
    },
    {
        "name": "qnb_orchestration_run",
        "description": (
            "에이전트 오케스트레이션의 플로를 실행합니다. `orch_<오케스트레이션>_<플로>` 도구와 같지만 항상 있는 도구라서, "
            "도구 목록을 새로 받지 않는 클라이언트에서도 쓸 수 있고 path를 주면 그 .orch 파일의 지금 내용을 먼저 등록한 뒤 "
            "실행합니다.\n" + PROTOCOL),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": ".orch 파일 경로 (주면 최신 내용으로 다시 등록한 뒤 실행)"},
                "orchestration": {"type": "string", "description": "오케스트레이션 이름"},
                "flow": {"type": "string", "description": "플로 이름 (오케스트레이션에 플로가 하나면 생략 가능)"},
                "inputs": {"type": "object", "description": "입력 노드 값 {노드 이름: 값}"},
                "input": {"description": "들어오는 연결이 없는 시작 노드에 들어갈 값"},
                "mode": {"type": "string", "enum": ["run", "plan"], "default": "run"},
                "cache_prompt": {"type": "string", "description": "이 세션에서만 쓰고 버리는 프롬프트"},
            },
            "required": ["orchestration"],
        },
    },
    {
        "name": "qnb_orchestration_step",
        "description": (
            "진행 중인 오케스트레이션 실행에 당신이 수행한 단계의 결과를 보냅니다. 각 step의 example을 채워 보내면 됩니다: "
            "{node, output} (prompt·web), {node, route} 또는 {node, route, output} (route·mux: 고른 출구), "
            "{node, sql: [...]} (database: 전용 DB에서 한 트랜잭션으로 실행해 마지막 SELECT 결과가 출력). "
            "응답은 다음 steps(status=waiting) 또는 display와 최종 output(status=done)입니다. waiting이면 계속 반복하세요. "
            "결과 하나라도 형식이 틀리면 아무것도 반영되지 않고, 오류에 기다리는 단계와 보낼 형식이 나옵니다."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
                "results": {"type": "array", "items": {"type": "object", "properties": {
                    "node": {"type": "string"}, "output": {}, "route": {"type": "string"},
                    "sql": {"type": "array", "items": {"type": "string"}}}, "required": ["node"]}},
            },
            "required": ["run_id", "results"],
        },
    },
    {
        "name": "qnb_orchestration_db",
        "description": (
            "오케스트레이션의 database 노드가 쓰는 전용 DB(오케스트레이션마다 별도 스키마)에서 SQL을 실행하거나(sql) "
            "테이블 구조를 봅니다(sql 생략). 읽기·쓰기 모두 가능하며 문장들은 한 트랜잭션으로 실행됩니다."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "orchestration": {"type": "string"},
                "path": {"type": "string", "description": "같은 이름이 여러 파일에 있을 때 구분"},
                "sql": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["orchestration"],
        },
    },
]
AUTHORING_NAMES = {t["name"] for t in AUTHORING_TOOLS}


def summary(path, o, owner_id=None):
    data = orch.to_json(o)
    if owner_id is not None:
        tools = {(t["orchestration"], t["flow"]): t["name"] for t in tools_for_owner(owner_id) if t["path"] == path}
        for f in data["flows"]:
            f["tool"] = tools.get((o.name, f["name"]))
        for n in data["nodes"]:
            if n["kind"] == "function":
                n["tool"] = tools.get((o.name, n["name"]))
    data["path"] = path
    return data


def _one(owner_id, wanted, path):
    from . import runtime

    matches = [(p, o, row) for p, o, row in registered(owner_id)
               if o.name == wanted and (not path or p == runtime.path(path))]
    if not matches:
        raise RequestError(f"등록된 오케스트레이션 `{wanted}`이 없습니다. qnb_orchestrations로 확인하세요.", 404)
    if len(matches) > 1:
        raise RequestError(f"`{wanted}`이 여러 파일에 있습니다: {', '.join(p for p, _, _ in matches)}. path를 지정하세요.", 409)
    return matches[0]


def call_authoring_tool(name, args, workspace, actor, mcp_session_id):
    from . import collab, orchdb, orchrun, runtime

    owner_id = workspace["owner_id"]
    account_id = actor.get("accountId")

    def read(path):
        try:
            return collab.staging.read_effective_text(owner_id, workspace["vm_id"], path)
        except RequestError as exc:
            if exc.status == 404:
                return None
            raise

    if name == "qnb_orchestrations":
        if args.get("path"):
            path = runtime.path(args["path"])
            source = read(path)
            if source is None:
                raise RequestError(f"{path} 파일이 없습니다.", 404)
            synced = sync_file(owner_id, path, source, account_id)
            return {"path": path, **synced,
                    "orchestrations": [summary(p, o, owner_id) for p, o, _ in registered(owner_id) if p == path]}
        return {"orchestrations": [summary(p, o, owner_id) for p, o, _ in registered(owner_id)]}

    if name == "qnb_orchestration_edit":
        path = runtime.path(args.get("path"))
        if not path.endswith(EXT):
            raise RequestError(f"오케스트레이션은 {EXT} 파일에 둡니다.")
        source = read(path)
        new_source, o, notes = edit_source(source or "", args.get("orchestration"), args.get("operations"))
        result = {"path": path, "changes": notes, "block": blocks_of(new_source)[o.name][1]}
        if args.get("dry_run"):
            return dict(result, dryRun=True, plan={f: plan_lines(o, o.flows[f]) for f in o.flows})
        if source is None:
            collab.staging.mutate_fs(workspace, actor, "write", path, text=new_source, create=True)
        else:
            collab.staging.edit_file(workspace, path, mcp_session_id, actor, new_text=new_source,
                                     auto_unstage_if_zero=True)
        synced = sync_file(owner_id, path, new_source, account_id)
        return dict(result, **synced, orchestration=summary(path, o, owner_id))

    if name == "qnb_orchestration_run":
        wanted, flow = args.get("orchestration"), args.get("flow")
        path = runtime.path(args["path"]) if args.get("path") else None
        if path:
            source = read(path)
            if source is None:
                raise RequestError(f"{path} 파일이 없습니다.", 404)
            synced = sync_file(owner_id, path, source, account_id)
            bad = [e for e in synced["errors"] if e.get("orchestration") in (wanted, None)]
            if bad:
                raise RequestError(f"{path}의 `{wanted}`에 오류가 있어 실행할 수 없습니다: "
                                   + "; ".join(f"{e.get('line')}행: {e['error']}" for e in bad))
        candidates = [t for t in tools_for_owner(owner_id)
                      if not t.get("function") and t["orchestration"] == wanted and (not path or t["path"] == path)]
        if not candidates:
            raise RequestError(f"등록된 오케스트레이션 `{wanted}`이 없습니다. path에 .orch 파일을 주거나 qnb_orchestrations로 "
                               "확인하세요.", 404)
        paths = sorted({t["path"] for t in candidates})
        if len(paths) > 1:
            raise RequestError(f"`{wanted}`이 여러 파일에 있습니다: {', '.join(paths)}. path를 지정하세요.", 409)
        flows = [t["flow"] for t in candidates]
        if flow is None and len(flows) == 1:
            flow = flows[0]
        t = next((t for t in candidates if t["flow"] == flow), None)
        if t is None:
            raise RequestError(f"플로를 flow에 지정하세요. `{wanted}`의 플로: {', '.join(flows)}", 404)
        call = {k: args[k] for k in ("input", "inputs", "mode", "cache_prompt") if k in args}
        res, failed = call_flow_tool(workspace, actor, t["name"], call, mcp_session_id)
        if failed:
            res["ok"] = False
        return res

    if name == "qnb_orchestration_step":
        res = orchrun.submit(workspace, actor, args.get("run_id"), args.get("results"))
        if res.get("status") == "error":
            res["ok"] = False
        return res

    if name == "qnb_orchestration_db":
        _, o, _ = _one(owner_id, args.get("orchestration"), args.get("path"))
        if not args.get("sql"):
            return orchdb.describe(owner_id, o.name)
        return orchdb.execute(owner_id, o.name, args["sql"])

    raise RequestError(f"알 수 없는 MCP 도구입니다: {name}", 404)
