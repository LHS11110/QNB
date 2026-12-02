"""MCP graph execution. Each submission resolves ready nodes and returns the next instructions."""
from __future__ import annotations

import base64
import json
import threading
import time
import uuid

from . import orchestration as orch
from .runtime import RequestError

RUN_TTL = 6 * 3600
MAX_STEPS = 200
MAX_MEDIA_BYTES = 8 << 20
TEXT_MEDIA = ("text", "csv")

_runs = {}
_sessions = {}   # mcp session id -> {"delivered": set(), "prompts": [str]}
_lock = threading.Lock()


class Run:
    def __init__(self, owner_id, path, line, source, orch_name, flow, value, session_id):
        self.id = "run_" + uuid.uuid4().hex[:12]
        self.owner_id = owner_id
        self.path, self.line, self.source = path, line, source
        self.orch_name, self.flow, self.value = orch_name, flow, value
        self.session_id = session_id
        self.values = {}       # node -> output value
        self.chosen = {}       # route / mux node -> chosen output port
        self.skipped = set()   # nodes none of whose inputs arrived
        self.waiting = {}      # node -> {"input": value}, handed to the agent
        self.trace = []
        self.steps = 0
        self.created = time.time()
        self.lock = threading.Lock()


# --------------------------------------------------------------------------- sessions and runs

def forget_session(session_id):
    """Discard the session's cache prompts (called when the MCP session closes)."""
    with _lock:
        _sessions.pop(session_id, None)


def _session(session_id):
    with _lock:
        return _sessions.setdefault(session_id, {"delivered": set(), "prompts": []})


def _reap():
    now = time.time()
    with _lock:
        for rid in [rid for rid, r in _runs.items() if now - r.created > RUN_TTL]:
            _runs.pop(rid, None)


def get(owner_id, run_id):
    _reap()
    with _lock:
        run = _runs.get(run_id)
    if run is None or run.owner_id != owner_id:
        raise RequestError(f"실행 `{run_id}`이 없습니다. 끝났거나 {RUN_TTL // 3600}시간이 지났습니다.", 404)
    return run


def load(run):
    from . import orchtools
    return orchtools.check_block(run.source, run.line)


def start(workspace, actor, session_id, *, path, line, source, orch_name, flow, value,
          cache_prompt=None):
    run = Run(workspace["owner_id"], path, line, source, orch_name, flow, value, session_id)
    if isinstance(cache_prompt, str) and cache_prompt.strip():
        s = _session(session_id)
        with _lock:
            s["prompts"].append(cache_prompt.strip())
    with _lock:
        _runs[run.id] = run
    return advance(run, workspace)


def walk(run, o):
    """Resolve starts and skipped branches, then queue every ready agent step."""
    f = o.flows[run.flow]
    order = orch.topo(f)
    cond = orch.conditional(f)
    for n in order:
        if n in run.values or n in run.skipped or n in run.waiting:
            continue
        inc = f.incoming(n)
        if any(a not in run.values and a not in run.skipped for a, _, _ in inc):
            continue
        active = [a for a, p, _ in inc if a in run.values and (p is None or run.chosen.get(a) == p)]
        branch = [(a, p) for a, p, _ in inc if p is not None or a in cond]
        live = [a for a, p in branch if a in run.values and (p is None or run.chosen.get(a) == p)]
        if (inc and not active) or (branch and not live):   # behind an exit that was not chosen
            run.skipped.add(n)
            continue
        if not inc:
            value = run.value
        elif len(active) == 1:
            value = run.values[active[0]]
        else:
            value = {a: run.values[a] for a in active}
        node = o.nodes[n]
        if node.kind == "start":
            run.values[n] = run.value
        else:
            run.waiting[n] = {"input": value}


def advance(run, workspace):
    o = load(run)
    t0 = time.monotonic()
    out = {"run_id": run.id, "orchestration": o.name, "flow": run.flow, "path": run.path}
    walk(run, o)
    out["ms"] = round((time.monotonic() - t0) * 1000)
    content = []
    if run.waiting:
        out["status"] = "waiting"
        out["steps"] = []
        for n, w in run.waiting.items():
            step, blocks = _step(workspace, run, o, n, w)
            out["steps"].append(step)
            content += blocks
        call = {"run_id": run.id, "results": [s["example"] for s in out["steps"]]}
        out["next"] = ("아직 끝나지 않았습니다. steps의 각 단계를 instruction대로 직접 수행하고, 결과를 example 형식에 채워 "
                       f"qnb_orchestration_step {json.dumps(call, ensure_ascii=False)} 처럼 보내세요. 여러 step은 서로 독립이므로 "
                       "한 번에 함께 보내도 됩니다. 사용자에게 묻지 말고 status가 done이 될 때까지 계속하세요. "
                       "steps에 없는 노드는 수행하지 마세요.")
    else:
        with _lock:
            _runs.pop(run.id, None)
        f = o.flows[run.flow]
        sinks = [n for n in f.nodes() if not f.outgoing(n) and n in run.values]
        out.update(status="done", output=run.values[sinks[0]] if len(sinks) == 1 else {n: run.values[n] for n in sinks},
                   skipped=sorted(run.skipped))
        out["next"] = "실행이 끝났습니다. output을 사용자에게 보여 주세요."
    out["trace"] = [{k: e[k] for k in ("node", "status", "port", "ms", "output", "error") if k in e} for e in run.trace]
    if content:
        out["_content"] = content
    return out


def _normalize_results(results):
    """Accept the usual shapes: a list of {node, …}, one {node, …}, or {node_name: output}."""
    if isinstance(results, dict):
        if "node" in results:
            return [results]
        return [{"node": k, **(v if isinstance(v, dict) and ({"output", "route", "sql", "port", "arguments"} & set(v)) else {"output": v})}
                for k, v in results.items()]
    return results


def _expected(o, run):
    """The waiting steps with the exact result shape for each (for error messages)."""
    return json.dumps([_example(o.nodes[n]) for n in run.waiting], ensure_ascii=False)


def submit(workspace, actor, run_id, results, executor=None):
    """Record the agent's results for waiting steps and continue the run.

    All results are checked first: one bad result changes nothing."""
    run = get(workspace["owner_id"], run_id)
    results = _normalize_results(results)
    with run.lock:
        get(workspace["owner_id"], run_id)  # A concurrent submission may have finished the run.
        o = load(run)
        if not isinstance(results, list) or not results:
            raise RequestError(f"`results`에 결과 목록이 필요합니다. 지금 보낼 형식: {_expected(o, run)}")
        if run.steps + len(results) > MAX_STEPS:
            raise RequestError(f"한 실행의 에이전트 단계는 {MAX_STEPS}개까지입니다.", 429)
        names = set()
        for r in results:
            name = r.get("node") if isinstance(r, dict) else None
            if not isinstance(name, str):
                raise RequestError(f"결과의 node에 단계 이름이 필요합니다. 보낼 형식: {_expected(o, run)}")
            if name in names:
                raise RequestError(f"`{name}` 단계의 결과를 한 번만 보내세요.")
            names.add(name)
            if name not in run.waiting:
                done = " (이미 제출된 단계)" if name in run.values else ""
                raise RequestError(f"`{name if name is not None else r}`은 지금 기다리는 단계가 아닙니다{done}. "
                                   f"기다리는 단계와 보낼 형식: {_expected(o, run)}", 409)
        decided = []
        for r in results:
            name = r["node"]
            node = o.nodes[name]
            try:
                decided.append((node, _result_value(node, run.waiting[name], r)))
            except RequestError as exc:
                raise RequestError(f"{exc} 형식 예: {json.dumps(_example(node), ensure_ascii=False)}", exc.status) from None
        for node, value in decided:
            try:
                if node.python or node.kind == "tool":
                    ex = executor or orch.qnb_executor(workspace, actor)
                    try:
                        result = ex.run(node, value, bound=True) if node.kind == "tool" else ex.run(node, value)
                    finally:
                        if executor is None:
                            ex.close()
                    value = orch.route_choice(node, value, result) if node.kind == "route" else result
                elif node.kind == "database":
                    from . import orchdb
                    result = orchdb.execute(workspace["owner_id"], o.name, value)
                    value = result.get("rows", result.get("statements", []))
            except Exception as exc:
                with _lock:
                    _runs.pop(run.id, None)
                return {"run_id": run.id, "status": "error", "node": node.name, "error": str(exc)}
            if node.kind in ("route", "mux"):
                run.chosen[node.name], value = value
            run.values[node.name] = value
            run.trace.append({"node": node.name, "status": "ok", "by": "agent", "output": orch.preview(value),
                              **({"port": run.chosen[node.name]} if node.name in run.chosen else {})})
            del run.waiting[node.name]
            run.steps += 1
        return advance(run, workspace)


def _result_value(node, w, r):
    if node.python or node.kind == "tool":
        if "arguments" not in r or (node.kind == "tool" and not isinstance(r["arguments"], dict)):
            raise RequestError(f"`{node.name}`에 호출할 arguments가 필요합니다.")
        arguments = r["arguments"]
        if node.tool and node.tool["args"] is not None:
            declared = node.tool["args"]
            if set(arguments) != set(declared):
                raise RequestError(f"도구 인자 이름은 {list(declared)}이어야 합니다.")
            for key, spec in declared.items():
                if "value" in spec and json.dumps(arguments[key], sort_keys=True) != json.dumps(spec["value"], sort_keys=True):
                    raise RequestError(f"도구 인자 `{key}`는 그래프에서 지정한 고정값입니다.")
        return arguments
    if node.kind in ("route", "mux"):
        port = r.get("route", r.get("port"))
        out = {k: r[k] for k in ("output",) if k in r}
        if port is None and isinstance(r.get("output"), str) and r["output"] in node.ports:
            port, out = r["output"], {}          # {node, output: "bug"}: the exit was put in output
        if port is None:
            raise RequestError(f"`{node.name}`은 출구를 고르는 노드입니다: route에 {', '.join(node.ports)} 중 하나를 보내세요.")
        try:
            return orch.route_choice(node, w["input"], {"port": port, **({"value": out["output"]} if out else {})})
        except orch.OrchestrationError as exc:
            raise RequestError(str(exc), 422) from None
    if node.kind == "database":
        sql = r.get("sql")
        statements = [sql] if isinstance(sql, str) else sql
        if not isinstance(statements, list) or not statements or not all(isinstance(stmt, str) and stmt.strip() for stmt in statements):
            raise RequestError(f"`{node.name}`의 sql에 SQL 문장이 필요합니다.")
        return statements
    if "output" not in r:
        raise RequestError(f"`{node.name}`의 결과를 output에 담아 보내세요.")
    value = r["output"]
    if len(json.dumps(value, ensure_ascii=False, default=str).encode()) > orch.MAX_VALUE_BYTES:
        raise RequestError(f"`{node.name}`의 결과가 {orch.MAX_VALUE_BYTES // 1024} KiB를 넘습니다.", 413)
    return value


# --------------------------------------------------------------------------- what the agent is told

def _example(node):
    """One result item for this node, ready to fill in and send."""
    if node.python or node.kind == "tool":
        return {"node": node.name, "arguments": {} if node.kind == "tool" else "<함수에 전달할 JSON 값>"}
    if node.kind == "route":
        return {"node": node.name, "route": f"<{' | '.join(node.ports)} 중 하나>"}
    if node.kind == "mux":
        return {"node": node.name, "route": f"<{' | '.join(node.ports)} 중 하나>", "output": "<다음 노드에 넘길 값>"}
    if node.kind == "database":
        return {"node": node.name, "sql": ["CREATE TABLE IF NOT EXISTS …", "INSERT …", "SELECT …"]}
    return {"node": node.name, "output": "<지시를 수행한 결과>"}


RESPOND = {
    "prompt": "지시를 수행해 결과를 {{node, output}}으로 보내세요.",
    "route": "입력을 보고 출구 하나를 고르세요: {ports}. {{node, route}}로 보내면 입력이 그 출구로 그대로 넘어가고, "
             "넘길 값을 바꾸려면 output도 함께 보내세요.",
    "mux": "모든 입력이 모였습니다(입력은 {{보낸 노드: 값}}). 출구 하나를 고르세요: {ports}. "
           "{{node, route, output}}으로 보내고, output을 생략하면 입력 전체가 넘어갑니다.",
    "database": "이 오케스트레이션 전용 DB(스키마 `{schema}`)에서 일하세요. {{node, sql: [\"…\", …]}}을 보내면 서버가 한 "
                "트랜잭션으로 실행하고 마지막 SELECT 결과(행 목록)가 이 노드의 출력이 됩니다. 먼저 살펴보려면 "
                "qnb_orchestration_db를 쓰세요.",
}


def _step(workspace, run, o, name, w):
    node = o.nodes[name]
    s = _session(run.session_id)
    f = o.flows[run.flow]
    step = {"node": name, "kind": node.kind, "instruction": node.prompt,
            "from": [f"{a}.{p}" if p else a for a, p, _ in f.incoming(name)] or ["(플로 입력)"],
            "to": [f"{name}.{p} -> {b}" if p else b for _, p, b in f.outgoing(name)]}
    groups = [g for g in o.groups_of(name) if g.preprompt]
    if groups:
        step["preprompts"] = [{"group": g.name, "text": g.preprompt} for g in groups]
    fresh, known = [], []
    for c in o.caches.values():
        key = (run.owner_id, run.path, o.name, c.name)
        if key in s["delivered"]:
            known.append(c.name)
        else:
            fresh.append({"name": c.name, "text": _cache_text(workspace, c)})
            s["delivered"].add(key)
    for i, text in enumerate(s["prompts"]):
        key = ("session", i)
        if key in s["delivered"]:
            known.append(f"세션 프롬프트 {i + 1}")
        else:
            fresh.append({"name": f"세션 프롬프트 {i + 1}", "text": text})
            s["delivered"].add(key)
    if fresh:
        step["cachePrompts"] = fresh
        step["cacheNote"] = "캐시 프롬프트는 이 세션에 한 번만 전달됩니다. 기억해 두고 이후 단계에도 계속 따르세요."
    if known:
        step["cacheInEffect"] = known
    schema = ""
    if node.kind == "database":
        from . import orchdb
        try:
            step["database"] = orchdb.describe(run.owner_id, o.name)
            schema = step["database"].get("schema", "")
        except RequestError as exc:
            step["database"] = {"error": str(exc)}
    if node.python or node.kind == "tool":
        step["target"] = node.executor_text()
        step["instruction"] = f"{step['target']}에 전달할 인자를 결정하세요."
    if node.ports:
        step["ports"] = node.ports
    step["respond"] = RESPOND.get(node.kind, RESPOND["prompt"]).format(ports=", ".join(node.ports), schema=schema)
    if node.python or node.kind == "tool":
        step["respond"] = "완성된 호출 인자를 {node, arguments}로 제출하면 서버가 지정된 대상을 실행합니다."
    step["example"] = _example(node)
    if node.tool and node.tool["args"] is not None:
        arguments = {}
        for key, spec in node.tool["args"].items():
            try:
                arguments[key] = orch.select(w["input"], spec["input"]) if "input" in spec else spec["value"]
            except orch.OrchestrationError:
                arguments[key] = f"<{key} 값>"
        step["example"]["arguments"] = arguments
    step["input"], blocks = _attach(workspace, w["input"], f"{name} 입력")
    return step, blocks


def _cache_text(workspace, c):
    src = c.source
    if "value" in src:
        return src["value"]
    from . import collab
    try:
        return collab.staging.read_effective_text(workspace["owner_id"], workspace["vm_id"], src["file"])
    except RequestError as exc:
        return f"(캐시 프롬프트 파일 {src['file']}을 읽지 못했습니다: {exc})"


# --------------------------------------------------------------------------- multimodal values

def _read_bytes(workspace, path):
    from . import runtime
    res = runtime.workspace(workspace["vm_id"], "read", path)
    return base64.b64decode(res["content"])


def _media_block(workspace, ref):
    """MCP content for a ``{"$media", "path", "mime"}`` reference."""
    path, mime, kind = ref["path"], ref.get("mime", "application/octet-stream"), ref.get("$media", "file")
    try:
        data = _read_bytes(workspace, path)
    except RequestError as exc:
        return None, f"{path}을 읽지 못했습니다: {exc}"
    if len(data) > MAX_MEDIA_BYTES:
        return None, f"{path}이 {MAX_MEDIA_BYTES >> 20} MiB를 넘어 첨부하지 않았습니다. 경로로 직접 여세요."
    b64 = base64.b64encode(data).decode()
    if kind == "image" or mime.startswith("image/"):
        return {"type": "image", "data": b64, "mimeType": mime}, None
    if kind == "audio" or mime.startswith("audio/"):
        return {"type": "audio", "data": b64, "mimeType": mime}, None
    uri = "qnb://workspace" + path
    if kind in TEXT_MEDIA or mime.startswith("text/") or mime == "application/json":
        return {"type": "resource", "resource": {"uri": uri, "mimeType": mime,
                                                 "text": data.decode("utf-8", errors="replace")}}, None
    return {"type": "resource", "resource": {"uri": uri, "mimeType": mime, "blob": b64}}, None


def _attach(workspace, value, label, limit=6):
    """Replace media references inside a value with notes, returning the content blocks to attach."""
    blocks = []

    def walk(v):
        if isinstance(v, dict) and "$media" in v and "path" in v:
            if len(blocks) >= limit:
                return dict(v, note="첨부 개수 제한으로 생략 — 경로로 여세요")
            block, err = _media_block(workspace, v)
            if block is None:
                return dict(v, note=err)
            blocks.append(block)
            return dict(v, attached=len(blocks))
        if isinstance(v, list):
            return [walk(x) for x in v]
        if isinstance(v, dict):
            return {k: walk(x) for k, x in v.items()}
        return v

    out = walk(value)
    if blocks:
        blocks.insert(0, {"type": "text", "text": f"[{label}에 첨부된 파일 {len(blocks)}개]"})
    return out, blocks
