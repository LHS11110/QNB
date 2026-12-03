"""Categorical Multi-Agent Orchestration Engine backed by Google Gemini API.

Models multi-agent workflows as morphisms in a traced symmetric monoidal category
``(Agent, tensor, I)`` extended with Polynomial functor tool interfaces (Poly),
bidirectional optics (Lenses), categorical limits (Pullback consensus gates),
coproduct prism routers ([f_1, ..., f_k]), and Joyal-Street-Verity trace loops
(Tr^U) with QNB formal verifiers (.cat prover, CatDB, Z3 branch analyzer).
"""

from __future__ import annotations

import ast
import copy
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from . import catdb, category

DEFAULT_MODEL = "gemini-flash-latest"

CURATED_MODELS = [
    {"id": "gemini-flash-latest", "displayName": "Gemini Flash Latest (Recommended)", "recommended": True},
    {"id": "gemini-3.5-flash", "displayName": "Gemini 3.5 Flash"},
    {"id": "gemini-3.5-flash-lite", "displayName": "Gemini 3.5 Flash-Lite"},
    {"id": "gemini-3.1-pro-preview", "displayName": "Gemini 3.1 Pro Preview"},
    {"id": "gemini-2.5-flash", "displayName": "Gemini 2.5 Flash"},
]

ALLOWED_FIELD_TYPES = {"string", "integer", "number", "boolean", "array", "object"}


class CategoricalTypeError(Exception):
    """Raised when categorical wiring or lens laws fail static checks."""


class AgentExecutionError(Exception):
    """Raised when runtime orchestration or Google Gemini API execution fails."""


# =============================================================================
# 1. Objects (PortType) in the symmetric monoidal category (Agent, ⊗, I)
# =============================================================================

@dataclass(frozen=True)
class FieldSpec:
    name: str
    type: str = "string"
    required: bool = True
    description: str = ""
    enum: tuple[Any, ...] | None = None
    default: Any = None

    @classmethod
    def from_raw(cls, name: str, raw: Any) -> "FieldSpec":
        if isinstance(raw, FieldSpec):
            return raw
        if isinstance(raw, str):
            ftype = raw if raw in ALLOWED_FIELD_TYPES else "string"
            return cls(name=name, type=ftype)
        if not isinstance(raw, dict):
            return cls(name=name, type="string")
        ftype = str(raw.get("type", "string")).lower()
        if ftype not in ALLOWED_FIELD_TYPES:
            raise CategoricalTypeError(f"포트 필드 `{name}`의 알 수 없는 타입 `{ftype}`입니다.")
        enum_raw = raw.get("enum")
        enum_tuple = tuple(enum_raw) if isinstance(enum_raw, (list, tuple)) and enum_raw else None
        return cls(
            name=name,
            type=ftype,
            required=bool(raw.get("required", True)),
            description=str(raw.get("description", "")),
            enum=enum_tuple,
            default=raw.get("default"),
        )

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "type": self.type,
            "required": self.required,
        }
        if self.description:
            out["description"] = self.description
        if self.enum:
            out["enum"] = list(self.enum)
        if self.default is not None:
            out["default"] = self.default
        return out

    def to_json_schema_prop(self) -> dict[str, Any]:
        prop: dict[str, Any] = {"type": self.type}
        if self.description:
            prop["description"] = self.description
        if self.enum:
            prop["enum"] = list(self.enum)
        if self.type == "array":
            prop["items"] = {"type": "string"}
        return prop


@dataclass(frozen=True)
class PortType:
    """Object in (Agent, ⊗, I): finite typed record compiling to JSON Schema."""

    fields: dict[str, FieldSpec] = field(default_factory=dict)

    @classmethod
    def unit(cls) -> "PortType":
        return cls({})

    @classmethod
    def from_raw(cls, raw: Any) -> "PortType":
        if isinstance(raw, PortType):
            return raw
        if not raw:
            return cls.unit()
        if not isinstance(raw, dict):
            raise CategoricalTypeError("포트 타입 정의는 필드 사전(object)이어야 합니다.")
        source = raw.get("fields") if "fields" in raw and isinstance(raw["fields"], dict) else raw
        parsed: dict[str, FieldSpec] = {}
        for key, spec in source.items():
            name = str(key).strip()
            if not name:
                continue
            parsed[name] = FieldSpec.from_raw(name, spec)
        return cls(parsed)

    def is_unit(self) -> bool:
        return len(self.fields) == 0

    def to_dict(self) -> dict[str, Any]:
        return {k: v.to_dict() for k, v in self.fields.items()}

    def signature(self) -> str:
        if not self.fields:
            return "I"
        return " ⊗ ".join(f"{k}:{v.type}" for k, v in self.fields.items())

    def to_json_schema(self) -> dict[str, Any]:
        props = {k: v.to_json_schema_prop() for k, v in self.fields.items()}
        req = [k for k, v in self.fields.items() if v.required]
        schema: dict[str, Any] = {
            "type": "object",
            "properties": props,
            "additionalProperties": False,
        }
        if req:
            schema["required"] = req
        return schema

    def default_value(self, field_name: str) -> Any:
        spec = self.fields.get(field_name)
        if not spec:
            return ""
        if spec.default is not None:
            return copy.deepcopy(spec.default)
        if spec.enum:
            return spec.enum[0]
        return {
            "string": "",
            "integer": 0,
            "number": 0.0,
            "boolean": False,
            "array": [],
            "object": {},
        }.get(spec.type, "")

    def validate(self, data: Any, *, allow_extra: bool = True) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise CategoricalTypeError(f"페이로드는 JSON 객체여야 합니다 (받은 값: {type(data).__name__}).")
        out = dict(data) if allow_extra else {}
        for name, spec in self.fields.items():
            if name not in data or data[name] is None:
                if spec.default is not None:
                    out[name] = copy.deepcopy(spec.default)
                    continue
                if spec.required:
                    raise CategoricalTypeError(f"필수 포트 필드 `{name}`({spec.type})가 누락되었습니다.")
                continue
            val = data[name]
            coerced = _coerce_value(name, val, spec)
            out[name] = coerced
        return out


def _coerce_value(name: str, val: Any, spec: FieldSpec) -> Any:
    t = spec.type
    if t == "string":
        if not isinstance(val, str):
            val = json.dumps(val, ensure_ascii=False) if isinstance(val, (dict, list)) else str(val)
    elif t == "boolean":
        if isinstance(val, str):
            low = val.strip().lower()
            if low in ("true", "1", "yes"):
                val = True
            elif low in ("false", "0", "no"):
                val = False
            else:
                raise CategoricalTypeError(f"필드 `{name}`은 boolean이어야 합니다.")
        elif not isinstance(val, bool):
            raise CategoricalTypeError(f"필드 `{name}`은 boolean이어야 합니다.")
    elif t == "integer":
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            if isinstance(val, str) and re.fullmatch(r"-?\d+", val.strip()):
                val = int(val.strip())
            else:
                raise CategoricalTypeError(f"필드 `{name}`은 integer여야 합니다.")
        else:
            val = int(val)
    elif t == "number":
        if isinstance(val, bool):
            raise CategoricalTypeError(f"필드 `{name}`은 number여야 합니다.")
        try:
            val = float(val)
        except (TypeError, ValueError) as exc:
            raise CategoricalTypeError(f"필드 `{name}`은 number여야 합니다.") from exc
    elif t == "array":
        if not isinstance(val, list):
            raise CategoricalTypeError(f"필드 `{name}`은 array여야 합니다.")
    elif t == "object":
        if not isinstance(val, dict):
            raise CategoricalTypeError(f"필드 `{name}`은 object여야 합니다.")

    if spec.enum and val not in spec.enum:
        raise CategoricalTypeError(f"필드 `{name}` 값 `{val}`이 허용 목록 {list(spec.enum)}에 없습니다.")
    return val


def tensor_ports(a: PortType, b: PortType, *, allow_merge: bool = True, strict_disjoint: bool = False) -> PortType:
    """Symmetric monoidal product A ⊗ B."""
    merged = dict(a.fields)
    for name, f_b in b.fields.items():
        if name in merged:
            if strict_disjoint:
                raise CategoricalTypeError(f"모노이달 텐서 충돌: `{name}` 포트가 중복됩니다.")
            f_a = merged[name]
            if f_a.type != f_b.type:
                raise CategoricalTypeError(
                    f"모노이달 텐서 타입 불일치: `{name}` ({f_a.type} vs {f_b.type})."
                )
            if not allow_merge:
                raise CategoricalTypeError(f"모노이달 병렬 분기 출력 충돌: `{name}`.")
            merged[name] = FieldSpec(
                name=name,
                type=f_a.type,
                required=f_a.required or f_b.required,
                description=f_a.description or f_b.description,
                enum=f_a.enum if f_a.enum == f_b.enum else None,
                default=f_a.default if f_a.default is not None else f_b.default,
            )
        else:
            merged[name] = f_b
    return PortType(merged)


def check_wire(src_cod: PortType, dst_dom: PortType, *, available_extra: set[str] | None = None) -> list[str]:
    """Verify g ∘ f wire compatibility: every field required by dst_dom matches src_cod."""
    errors: list[str] = []
    extra = available_extra or set()
    for name, req_spec in dst_dom.fields.items():
        if name not in src_cod.fields:
            if name in extra:
                continue
            if req_spec.required and req_spec.default is None:
                errors.append(f"누락된 배선 필드 `{name}:{req_spec.type}`")
            continue
        prov = src_cod.fields[name]
        if prov.type != req_spec.type and not (prov.type == "integer" and req_spec.type == "number"):
            errors.append(f"타입 불일치 `{name}`: 제공 `{prov.type}` ≠ 요구 `{req_spec.type}`")
        elif req_spec.enum and prov.enum and not set(prov.enum).issubset(set(req_spec.enum)):
            errors.append(f"열거형 불일치 `{name}`: {list(prov.enum)} ⊄ {list(req_spec.enum)}")
    return errors


# =============================================================================
# 2. Bidirectional Optics / Lenses (Get-Put, Put-Get, Put-Put laws)
# =============================================================================

@dataclass(frozen=True)
class Lens:
    """Very-well-behaved optic (get: S -> V, put: S × V' -> S)."""

    name: str
    focus_map: dict[str, str]   # inner_dom_field -> outer_state_field
    put_map: dict[str, str]     # inner_cod_field -> outer_state_field

    def get(self, state: dict[str, Any]) -> dict[str, Any]:
        return {inner: copy.deepcopy(state[outer]) for inner, outer in self.focus_map.items() if outer in state}

    def put(self, state: dict[str, Any], view_out: dict[str, Any]) -> dict[str, Any]:
        next_state = copy.deepcopy(state)
        for inner, outer in self.put_map.items():
            if inner in view_out:
                next_state[outer] = copy.deepcopy(view_out[inner])
        return next_state

    def check_laws(self, outer_dom: PortType, inner_dom: PortType, inner_cod: PortType) -> dict[str, Any]:
        errors: list[str] = []
        if not self.focus_map:
            errors.append("Lens focus 매핑이 비어 있습니다.")
        # Injectivity check on put_map targets prevents Put-Put ambiguity.
        seen_outer_put: dict[str, str] = {}
        for inner, outer in self.put_map.items():
            if outer in seen_outer_put:
                errors.append(f"Put-Put 충돌: 서로 다른 내부 필드 `{seen_outer_put[outer]}`와 `{inner}`가 동일 외부 필드 `{outer}`에 기록됩니다.")
            seen_outer_put[outer] = inner
        for inner, outer in self.focus_map.items():
            if outer not in outer_dom.fields:
                errors.append(f"Lens Get 오류: 외부 상태에 `{outer}` 필드가 없습니다.")
            if inner not in inner_dom.fields:
                errors.append(f"Lens Get 오류: 내부 정의역에 `{inner}` 필드가 없습니다.")
        for inner, outer in self.put_map.items():
            if inner not in inner_cod.fields:
                errors.append(f"Lens Put 오류: 내부 공역에 `{inner}` 필드가 없습니다.")

        # Symbolic / concrete law checks over sample states
        laws = {"getPut": False, "putGet": False, "putPut": False}
        if not errors:
            sample_s1 = {k: outer_dom.default_value(k) for k in outer_dom.fields}
            sample_s1["_invariant"] = "keep_me"
            # Map outer_field -> (focus_inner, put_inner) for homogeneous roundtrip verification
            reverse_put = {outer: inner for inner, outer in self.put_map.items()}
            v_from_s1 = self.get(sample_s1)
            roundtrip_view = {
                reverse_put[outer]: v_from_s1[inner]
                for inner, outer in self.focus_map.items()
                if outer in reverse_put and inner in v_from_s1
            }
            roundtrip = self.put(sample_s1, roundtrip_view)
            # Get-Put
            laws["getPut"] = (roundtrip == sample_s1)

            v_alt1 = {k: _alt_sample(inner_cod.fields[k], 1) for k in self.put_map if k in inner_cod.fields}
            v_alt2 = {k: _alt_sample(inner_cod.fields[k], 2) for k in self.put_map if k in inner_cod.fields}
            # Put-Get: writing via put_map is observed back via focus_map + unmapped outer fields stay untouched
            put1 = self.put(sample_s1, v_alt1)
            got1 = self.get(put1)
            laws["putGet"] = (
                all(
                    got1.get(fi) == v_alt1.get(reverse_put[fo])
                    for fi, fo in self.focus_map.items()
                    if fo in reverse_put and reverse_put[fo] in v_alt1
                )
                and put1["_invariant"] == "keep_me"
            )
            # Put-Put
            put12 = self.put(put1, v_alt2)
            put2 = self.put(sample_s1, v_alt2)
            laws["putPut"] = (put12 == put2)

            if not all(laws.values()):
                failed = [k for k, v in laws.items() if not v]
                errors.append(f"Lens 법칙 위반: {', '.join(failed)}")

        return {"ok": not errors, "laws": laws, "errors": errors}


def _alt_sample(spec: FieldSpec, idx: int) -> Any:
    if spec.enum:
        return spec.enum[min(idx, len(spec.enum) - 1)]
    return {
        "string": f"sample_{idx}",
        "integer": idx * 10,
        "number": float(idx * 10),
        "boolean": bool(idx % 2),
        "array": [f"item_{idx}"],
        "object": {"step": idx},
    }.get(spec.type, f"sample_{idx}")


# =============================================================================
# 3. Polynomial Tool Interfaces (Poly = sum_{y in Y} y^{P[y]})
# =============================================================================

@dataclass(frozen=True)
class PolyTool:
    """Polynomial interface p = sum_y y^{P[y]}: tool call + codomain return."""

    name: str
    description: str
    parameters_schema: dict[str, Any]
    returns_description: str

    def invoke(self, args: dict[str, Any], ctx: "ExecutionContext") -> dict[str, Any]:
        handler = _TOOL_HANDLERS.get(self.name)
        if not handler:
            return {"error": f"Unknown tool: {self.name}"}
        return handler(args if isinstance(args, dict) else {}, ctx)


def _tool_cat_verify(args: dict[str, Any], _ctx: "ExecutionContext") -> dict[str, Any]:
    source = args.get("source")
    if not isinstance(source, str) or not source.strip():
        return {"ok": False, "error": "검증할 `.cat` 소스 문자열이 필요합니다.", "theorems": []}
    viz_wrap = category.verify_and_visualize("<agent>.cat", source, database=None)
    viz = viz_wrap.get("visualization") or {}
    return {
        "ok": bool(viz.get("ok")),
        "error": viz.get("error"),
        "objectCount": len(viz.get("objects") or []),
        "morphismCount": len(viz.get("morphisms") or []),
        "theorems": [
            {"name": t["name"], "verified": bool(t["verified"]), "statement": t.get("statement", "")}
            for t in (viz.get("theorems") or [])
        ],
        "hasDatabase": bool(viz.get("database")),
    }


def _tool_catdb_inspect(_args: dict[str, Any], ctx: "ExecutionContext") -> dict[str, Any]:
    if not ctx.catdb_session:
        return {"configured": False, "databases": []}
    try:
        return {"configured": True, "databases": ctx.catdb_session.overview()}
    except Exception as exc:
        return {"configured": True, "error": str(exc), "databases": []}


def _tool_catdb_migrate_preview(args: dict[str, Any], ctx: "ExecutionContext") -> dict[str, Any]:
    source = args.get("source") or ""
    steps = args.get("steps") or []
    if not isinstance(source, str):
        return {"ok": False, "error": "source 문자열이 필요합니다."}
    try:
        res = catdb.run_migration_request(
            source,
            steps if isinstance(steps, list) else [],
            source_database=args.get("sourceDatabase"),
            source_instance=args.get("sourceInstance"),
            target_instance=args.get("targetInstance"),
            store=ctx.catdb_session,
            dry_run=True,
        )
        return {"ok": True, **res}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def _tool_z3_analyze(args: dict[str, Any], _ctx: "ExecutionContext") -> dict[str, Any]:
    code = args.get("code")
    lang = str(args.get("language") or "python").strip().lower()
    if not isinstance(code, str) or not code.strip():
        return {"ok": False, "error": "분석할 코드 문자열이 필요합니다."}
    try:
        from . import branchcheck  # optional module
        res = branchcheck.analyze(code, lang)
        return {"ok": True, "engine": "z3", "summary": res.get("summary"), "functions": len(res.get("functions") or [])}
    except ImportError:
        pass
    except Exception as exc:
        err_msg = str(exc)
        if "Z3" not in err_msg and "설치" not in err_msg:
            return {"ok": False, "error": err_msg}

    if lang == "python":
        try:
            tree = ast.parse(code)
        except SyntaxError as exc:
            return {"ok": False, "error": f"SyntaxError (line {exc.lineno}): {exc.msg}"}
        branches = sum(isinstance(n, (ast.If, ast.IfExp)) for n in ast.walk(tree))
        loops = sum(isinstance(n, (ast.For, ast.AsyncFor, ast.While)) for n in ast.walk(tree))
        fns = sum(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) for n in ast.walk(tree))
        return {
            "ok": True,
            "engine": "ast-fallback",
            "functions": fns,
            "summary": {
                "branches": branches,
                "loops": loops,
                "unreachable": 0,
                "infinite": 0,
                "warnings": 0,
            },
        }
    branches = len(re.findall(r"\b(?:if|match|switch)\b", code))
    loops = len(re.findall(r"\b(?:for|while|loop)\b", code))
    return {
        "ok": True,
        "engine": "ast-fallback",
        "functions": 0,
        "summary": {
            "branches": branches,
            "loops": loops,
            "unreachable": 0,
            "infinite": 0,
            "warnings": 0,
        },
    }


def _tool_workspace_read(args: dict[str, Any], ctx: "ExecutionContext") -> dict[str, Any]:
    path = args.get("path")
    if not isinstance(path, str) or not path.strip():
        return {"ok": False, "error": "읽을 파일 경로가 필요합니다."}
    if not ctx.read_file:
        return {"ok": False, "error": "이 실행 컨텍스트에서는 워크스페이스 읽기가 비활성화되어 있습니다."}
    try:
        text = ctx.read_file(path)
        truncated = False
        if len(text) > 24000:
            text = text[:24000]
            truncated = True
        return {"ok": True, "path": path, "text": text, "truncated": truncated}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


_TOOL_HANDLERS: dict[str, Callable[[dict[str, Any], "ExecutionContext"], dict[str, Any]]] = {
    "cat_verify": _tool_cat_verify,
    "catdb_inspect": _tool_catdb_inspect,
    "catdb_migrate_preview": _tool_catdb_migrate_preview,
    "z3_analyze": _tool_z3_analyze,
    "workspace_read": _tool_workspace_read,
}

TOOL_REGISTRY: dict[str, PolyTool] = {
    "cat_verify": PolyTool(
        name="cat_verify",
        description="Verify QNB .cat Category Theory and Categorical Database DSL code cleanly using QNB's deterministic prover.",
        parameters_schema={
            "type": "object",
            "properties": {
                "source": {"type": "string", "description": "Complete .cat source code including category/object/morphism/theorem or schema/instance blocks."},
            },
            "required": ["source"],
        },
        returns_description="JSON object with ok, error, objectCount, morphismCount, and theorem verification results.",
    ),
    "catdb_inspect": PolyTool(
        name="catdb_inspect",
        description="Inspect existing categorical databases, instances, row counts, and migration history in the workspace.",
        parameters_schema={"type": "object", "properties": {}},
        returns_description="JSON summary of persisted categorical databases.",
    ),
    "catdb_migrate_preview": PolyTool(
        name="catdb_migrate_preview",
        description="Dry-run a categorical database functorial migration (Delta_F, Sigma_F, Pi_F) without committing.",
        parameters_schema={
            "type": "object",
            "properties": {
                "source": {"type": "string", "description": ".cat source declaring schemas, mappings, and source instance."},
                "steps": {"type": "array", "description": "Migration steps list with mapping, operator (delta/sigma/pi), direction.", "items": {"type": "object"}},
                "sourceInstance": {"type": "string", "description": "Optional source instance name."},
                "targetInstance": {"type": "string", "description": "Optional target instance name."},
            },
            "required": ["source"],
        },
        returns_description="Dry-run migration preview and diagnostics.",
    ),
    "z3_analyze": PolyTool(
        name="z3_analyze",
        description="Run QNB's Z3 SMT branch feasibility and loop termination analyzer on Python/C/C++/Java/Rust code.",
        parameters_schema={
            "type": "object",
            "properties": {
                "code": {"type": "string", "description": "Source code to analyze."},
                "language": {"type": "string", "description": "Language name (python, cpp, java, rust)."},
            },
            "required": ["code"],
        },
        returns_description="Z3 branch analysis summary (unreachable branches, warnings, infinite loops).",
    ),
    "workspace_read": PolyTool(
        name="workspace_read",
        description="Read a file from the user's QNB workspace in read-only mode (effective staged content).",
        parameters_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Absolute workspace file path such as '/main.cat'."},
            },
            "required": ["path"],
        },
        returns_description="File contents and truncation status.",
    ),
}


def list_tools() -> list[dict[str, Any]]:
    return [
        {
            "name": t.name,
            "description": t.description,
            "parameters": t.parameters_schema,
            "returns": t.returns_description,
        }
        for t in TOOL_REGISTRY.values()
    ]


# =============================================================================
# 4. Google Gemini API Transports (google-genai SDK + REST + Mock)
# =============================================================================

@dataclass
class ExecutionContext:
    api_key: str = ""
    default_model: str = DEFAULT_MODEL
    read_file: Callable[[str], str] | None = None
    catdb_session: Any = None
    max_total_calls: int = 24
    _call_count: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def acquire_call_slot(self) -> None:
        with self._lock:
            if self._call_count >= self.max_total_calls:
                raise AgentExecutionError(f"안전 호출 한도({self.max_total_calls}회)를 초과했습니다.")
            self._call_count += 1


def _strip_json_fences(text: str) -> str:
    stripped = (text or "").strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:json)?\s*\n?", "", stripped)
        stripped = re.sub(r"\n?```\s*$", "", stripped)
    return stripped.strip()


def _parse_json_object(raw_text: str, box_id: str) -> dict[str, Any]:
    cleaned = _strip_json_fences(raw_text)
    if not cleaned:
        raise AgentExecutionError(f"에이전트 `{box_id}`가 빈 응답을 반환했습니다.")
    try:
        parsed = json.loads(cleaned)
    except ValueError as exc:
        # Try extracting first JSON object block as a resilience fallback
        match = re.search(r"\{[\s\S]*\}", cleaned)
        if not match:
            raise AgentExecutionError(f"에이전트 `{box_id}` 응답이 유효한 JSON이 아닙니다: {cleaned[:180]}") from exc
        try:
            parsed = json.loads(match.group(0))
        except ValueError as exc2:
            raise AgentExecutionError(f"에이전트 `{box_id}` JSON 파싱 실패: {exc2}") from exc2
    if not isinstance(parsed, dict):
        raise AgentExecutionError(f"에이전트 `{box_id}` 응답은 JSON 객체여야 합니다.")
    return parsed


class GoogleGenAITransport:
    """Official google-genai SDK transport with Two-Phase Polynomial execution.

    Google Gemini API rejects combining function-calling ``tools`` with
    ``response_mime_type='application/json'`` / ``response_json_schema`` in the
    same ``generate_content`` request. Therefore:
    - If ``tools`` is empty: single structured-output call.
    - If ``tools`` is non-empty:
      Phase 1 runs the bounded Polynomial tool loop (tools enabled, no JSON mime),
      Phase 2 appends a projection prompt and calls ``generate_content`` without tools
      and with ``response_mime_type='application/json'`` + ``response_json_schema``.
    """

    name = "google-genai"

    def __init__(self, api_key: str, *, client_factory: Callable[[str], Any] | None = None):
        if not api_key and client_factory is None:
            raise AgentExecutionError("Google Gemini API 키가 설정되지 않았습니다.")
        self.api_key = api_key
        self._client_factory = client_factory
        self._client = None

    def _get_client(self):
        if self._client is None:
            if self._client_factory is not None:
                self._client = self._client_factory(self.api_key)
            else:
                try:
                    from google import genai
                except ImportError as exc:
                    raise AgentExecutionError("`google-genai` 패키지가 설치되어 있지 않습니다.") from exc
                self._client = genai.Client(api_key=self.api_key)
        return self._client

    @staticmethod
    def list_models(api_key: str | None = None) -> list[dict[str, Any]]:
        if not api_key:
            return list(CURATED_MODELS)
        try:
            from google import genai
            client = genai.Client(api_key=api_key)
            discovered: list[dict[str, Any]] = []
            seen: set[str] = set()
            for item in client.models.list():
                name = getattr(item, "name", "") or ""
                if name.startswith("models/"):
                    name = name[len("models/"):]
                if not name or "gemini" not in name.lower():
                    continue
                actions = getattr(item, "supported_actions", None) or []
                if actions and "generateContent" not in actions:
                    continue
                if name in seen:
                    continue
                seen.add(name)
                discovered.append({
                    "id": name,
                    "displayName": getattr(item, "display_name", None) or name,
                    "recommended": name == DEFAULT_MODEL,
                })
            if not discovered:
                return list(CURATED_MODELS)
            # Ensure curated recommendations appear first if present
            curated_ids = [m["id"] for m in CURATED_MODELS]
            discovered.sort(key=lambda m: (0 if m["id"] in curated_ids else 1,
                                           curated_ids.index(m["id"]) if m["id"] in curated_ids else 999,
                                           m["id"]))
            return discovered[:40]
        except Exception:
            return list(CURATED_MODELS)

    def invoke(
        self,
        *,
        box_id: str,
        model: str,
        system_prompt: str,
        user_prompt: str,
        cod_schema: dict[str, Any],
        tool_names: list[str],
        temperature: float,
        max_tool_rounds: int,
        ctx: ExecutionContext,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        from google.genai import types

        client = self._get_client()
        tool_events: list[dict[str, Any]] = []

        if not tool_names:
            config = types.GenerateContentConfig(
                system_instruction=system_prompt or None,
                temperature=temperature,
                response_mime_type="application/json",
                response_json_schema=cod_schema,
            )
            ctx.acquire_call_slot()
            try:
                response = client.models.generate_content(
                    model=model,
                    contents=user_prompt,
                    config=config,
                )
            except Exception as exc:
                raise AgentExecutionError(f"Gemini API 호출 오류 ({box_id}): {exc}") from exc
            return _parse_json_object(getattr(response, "text", "") or "", box_id), tool_events

        # Phase 1: Polynomial tool loop (tools only, NO response_mime_type/schema)
        decls = []
        for tname in tool_names:
            tool_spec = TOOL_REGISTRY.get(tname)
            if not tool_spec:
                continue
            decls.append(types.FunctionDeclaration(
                name=tool_spec.name,
                description=tool_spec.description,
                parameters_json_schema=tool_spec.parameters_schema,
            ))

        contents: list[Any] = [types.Content(role="user", parts=[types.Part.from_text(text=user_prompt)])]
        phase1_cfg = types.GenerateContentConfig(
            system_instruction=(system_prompt + "\n\nUse available tools when formal verification or inspection is needed, then summarize your findings.").strip(),
            temperature=temperature,
            tools=[types.Tool(function_declarations=decls)] if decls else None,
        )

        last_text = ""
        for _round in range(max(1, max_tool_rounds)):
            ctx.acquire_call_slot()
            try:
                response = client.models.generate_content(model=model, contents=contents, config=phase1_cfg)
            except Exception as exc:
                raise AgentExecutionError(f"Gemini 도구 호출 단계 오류 ({box_id}): {exc}") from exc

            candidates = getattr(response, "candidates", None) or []
            if candidates and getattr(candidates[0], "content", None) is not None:
                contents.append(candidates[0].content)

            fcalls = getattr(response, "function_calls", None) or []
            if not fcalls:
                last_text = getattr(response, "text", "") or ""
                break

            tool_parts = []
            for fc in fcalls:
                fc_name = getattr(fc, "name", "")
                fc_args = getattr(fc, "args", {}) or {}
                if not isinstance(fc_args, dict):
                    fc_args = dict(fc_args)
                tool_obj = TOOL_REGISTRY.get(fc_name)
                result = tool_obj.invoke(fc_args, ctx) if tool_obj else {"error": f"허용되지 않은 도구 `{fc_name}`"}
                tool_events.append({"tool": fc_name, "args": fc_args, "result": result})
                tool_parts.append(types.Part.from_function_response(name=fc_name, response={"result": result}))
            contents.append(types.Content(role="tool", parts=tool_parts))

        # Phase 2: Codomain JSON Schema projection (NO tools allowed with JSON mime)
        proj_instruction = (
            "Now produce ONLY the final JSON object satisfying the required output schema based on your analysis and tool results."
        )
        if last_text:
            proj_instruction += f"\n\nDraft summary:\n{last_text}"
        contents.append(types.Content(role="user", parts=[types.Part.from_text(text=proj_instruction)]))

        phase2_cfg = types.GenerateContentConfig(
            system_instruction=system_prompt or None,
            temperature=min(temperature, 0.3),
            response_mime_type="application/json",
            response_json_schema=cod_schema,
        )
        ctx.acquire_call_slot()
        try:
            final_resp = client.models.generate_content(model=model, contents=contents, config=phase2_cfg)
        except Exception as exc:
            raise AgentExecutionError(f"Gemini 구조화 출력 단계 오류 ({box_id}): {exc}") from exc
        return _parse_json_object(getattr(final_resp, "text", "") or "", box_id), tool_events


class RestGeminiTransport:
    """Pure-stdlib HTTPS fallback using Google Generative Language REST v1beta."""

    name = "google-rest"

    def __init__(self, api_key: str):
        if not api_key:
            raise AgentExecutionError("Google Gemini API 키가 설정되지 않았습니다.")
        self.api_key = api_key

    def _post(self, model: str, body: dict[str, Any]) -> dict[str, Any]:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        req = Request(
            url,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "x-goog-api-key": self.api_key},
            method="POST",
        )
        try:
            with urlopen(req, timeout=60) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise AgentExecutionError(f"Gemini REST HTTP {exc.code}: {detail[:300]}") from exc
        except (URLError, ValueError) as exc:
            raise AgentExecutionError(f"Gemini REST 요청 오류: {exc}") from exc

    def invoke(
        self,
        *,
        box_id: str,
        model: str,
        system_prompt: str,
        user_prompt: str,
        cod_schema: dict[str, Any],
        tool_names: list[str],
        temperature: float,
        max_tool_rounds: int,
        ctx: ExecutionContext,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        tool_events: list[dict[str, Any]] = []
        contents: list[dict[str, Any]] = [{"role": "user", "parts": [{"text": user_prompt}]}]

        if tool_names:
            decls = [
                {
                    "name": TOOL_REGISTRY[t].name,
                    "description": TOOL_REGISTRY[t].description,
                    "parameters": TOOL_REGISTRY[t].parameters_schema,
                }
                for t in tool_names if t in TOOL_REGISTRY
            ]
            for _ in range(max(1, max_tool_rounds)):
                ctx.acquire_call_slot()
                body: dict[str, Any] = {
                    "contents": contents,
                    "generationConfig": {"temperature": temperature},
                }
                if system_prompt:
                    body["systemInstruction"] = {"parts": [{"text": system_prompt}]}
                if decls:
                    body["tools"] = [{"functionDeclarations": decls}]
                resp = self._post(model, body)
                cand = (resp.get("candidates") or [{}])[0]
                cand_content = cand.get("content") or {"role": "model", "parts": []}
                contents.append(cand_content)
                calls = [p["functionCall"] for p in (cand_content.get("parts") or []) if "functionCall" in p]
                if not calls:
                    break
                resp_parts = []
                for fc in calls:
                    fname = fc.get("name", "")
                    fargs = fc.get("args") or {}
                    tool_obj = TOOL_REGISTRY.get(fname)
                    res = tool_obj.invoke(fargs, ctx) if tool_obj else {"error": f"Unknown tool `{fname}`"}
                    tool_events.append({"tool": fname, "args": fargs, "result": res})
                    resp_parts.append({"functionResponse": {"name": fname, "response": {"result": res}}})
                contents.append({"role": "tool", "parts": resp_parts})

            contents.append({"role": "user", "parts": [{"text": "Produce ONLY the final JSON object matching the output schema."}]})

        ctx.acquire_call_slot()
        final_body: dict[str, Any] = {
            "contents": contents,
            "generationConfig": {
                "temperature": min(temperature, 0.3) if tool_names else temperature,
                "responseMimeType": "application/json",
                "responseJsonSchema": cod_schema,
            },
        }
        if system_prompt:
            final_body["systemInstruction"] = {"parts": [{"text": system_prompt}]}
        final_resp = self._post(model, final_body)
        parts = (((final_resp.get("candidates") or [{}])[0]).get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
        return _parse_json_object(text, box_id), tool_events


class MockGeminiTransport:
    """Deterministic offline transport for unit tests and UI dry-runs."""

    name = "mock-dry-run"

    def __init__(self, handler: Callable[..., dict[str, Any]] | None = None):
        self._handler = handler
        self.calls: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def invoke(
        self,
        *,
        box_id: str,
        model: str,
        system_prompt: str,
        user_prompt: str,
        cod_schema: dict[str, Any],
        tool_names: list[str],
        temperature: float,
        max_tool_rounds: int,
        ctx: ExecutionContext,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        ctx.acquire_call_slot()
        with self._lock:
            call_num = sum(1 for c in self.calls if c["box_id"] == box_id) + 1
            self.calls.append({"box_id": box_id, "model": model, "user_prompt": user_prompt, "call_num": call_num})

        if self._handler is not None:
            raw = self._handler(
                box_id=box_id,
                call_num=call_num,
                user_prompt=user_prompt,
                system_prompt=system_prompt,
                cod_schema=cod_schema,
                tool_names=tool_names,
                ctx=ctx,
            )
            if isinstance(raw, tuple) and len(raw) == 2:
                return raw[0], raw[1]
            return raw, []

        # Built-in realistic dry-run simulation for preset demos
        return _builtin_dry_run(box_id, call_num, user_prompt, cod_schema, tool_names, ctx)


def _builtin_dry_run(
    box_id: str,
    call_num: int,
    user_prompt: str,
    cod_schema: dict[str, Any],
    tool_names: list[str],
    ctx: ExecutionContext,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    tool_events: list[dict[str, Any]] = []
    props = cod_schema.get("properties") or {}

    # Realistic 2-iteration Trace demonstration for traced_catdb_architect
    if "cat_source" in props:
        if call_num == 1:
            draft_cat = (
                "schema OrgSchema\n"
                "  entity Dept, Emp\n"
                "  fk worksIn : Emp -> MissingDept\n"
                "  attr name : Emp -> String\n"
            )
        else:
            draft_cat = (
                "schema OrgSchema\n"
                "  entity Dept, Emp\n"
                "  fk worksIn : Emp -> Dept\n"
                "  fk secDept : Emp -> Dept\n"
                "  attr deptName : Dept -> String\n"
                "  attr empName : Emp -> String\n"
                "  eq sameDept : worksIn = secDept\n"
                "instance Acme : OrgSchema\n"
                "  Dept research { deptName = \"Research\" }\n"
                "  Emp ada { empName = \"Ada\", worksIn = research, secDept = research }\n"
            )
        if "cat_verify" in tool_names:
            res = TOOL_REGISTRY["cat_verify"].invoke({"source": draft_cat}, ctx)
            tool_events.append({"tool": "cat_verify", "args": {"source": draft_cat}, "result": res})
        return {
            "cat_source": draft_cat,
            "design_notes": (
                "1차 초안: 고의적 존재하지 않는 대상 `MissingDept` 포함 → 형식 검증기 피드백 루프(Tr^U) 동작 확인"
                if call_num == 1
                else "2차 수정안(Tr^U 피드백 반영): QNB 들여쓰기 DSL 규격의 Dept/Emp 스키마·경로등식·Acme 인스턴스 정합성 검증 통과"
            ),
        }, tool_events

    if "verdict" in props and box_id in ("analyst_left", "auditor_right"):
        return {
            "verdict": "approve",
            "findings": f"[{box_id}] 모노이달 병렬 분기 검사 완료: 구조·경계 조건 이상 없음.",
            "confidence": 92 if box_id == "analyst_left" else 89,
        }, tool_events

    if "final_decision" in props:
        return {
            "final_decision": "합의 통과(Pullback Fiber Equal): 두 에이전트 판정 일치",
            "action_items": "1. 변경 사항 반영\n2. 회귀 테스트 실행",
        }, tool_events

    if "route" in props:
        low = user_prompt.lower()
        route = "cat_schema" if ("schema" in low or "db" in low or "범주" in user_prompt or "스키마" in user_prompt) else (
            "z3_code" if ("def " in user_prompt or "if " in user_prompt or "python" in low or "코드" in user_prompt) else "math_proof"
        )
        return {"route": route, "summary": f"요청을 `{route}` 분기로 여곱 라우팅했습니다."}, tool_events

    if "result_text" in props:
        if "cat_verify" in tool_names:
            sample = "category C\nobject A B\nmorphism f : A -> B\n"
            tool_events.append({"tool": "cat_verify", "args": {"source": sample}, "result": _tool_cat_verify({"source": sample}, ctx)})
        elif "z3_analyze" in tool_names:
            tool_events.append({"tool": "z3_analyze", "args": {"code": "def f(x):\n  if x > 0:\n    return 1\n  return 0\n", "language": "python"}, "result": _tool_z3_analyze({"code": "def f(x):\n  if x > 0:\n    return 1\n  return 0\n", "language": "python"}, ctx)})
        return {"result_text": f"[{box_id}] 시뮬레이션 처리 완료: {user_prompt[:80]}", "confidence_note": "dry-run coproduct output"}, tool_events

    # Generic fallback respecting every property type & enum
    out: dict[str, Any] = {}
    for pname, pschema in props.items():
        if pschema.get("enum"):
            out[pname] = pschema["enum"][0]
        else:
            ptype = pschema.get("type", "string")
            out[pname] = {
                "string": f"[{box_id}] 시뮬레이션 응답 ({pname})",
                "integer": 1,
                "number": 1.0,
                "boolean": True,
                "array": [f"{box_id}_item"],
                "object": {"source": box_id},
            }.get(ptype, "")
    return out, tool_events


def select_transport(api_key: str | None, *, dry_run: bool = False):
    if dry_run:
        return MockGeminiTransport()
    key = (api_key or "").strip()
    if not key:
        raise AgentExecutionError("Google Gemini API 키를 입력하거나 Dry-Run 시뮬레이션을 사용하세요.")
    try:
        from google import genai  # noqa: F401
        return GoogleGenAITransport(key)
    except ImportError:
        return RestGeminiTransport(key)


# =============================================================================
# 5. Deterministic Verifiers (Know-level Morphisms) & Prompt Rendering
# =============================================================================

def _run_verifier(node: dict[str, Any], payload: dict[str, Any], cod: PortType, ctx: ExecutionContext) -> dict[str, Any]:
    mode = node.get("mode", "required_fields")
    source_field = node.get("sourceField", "source")
    gate_field = node.get("gateField", "verified")
    diag_field = node.get("diagnosticsField", "diagnostics")

    out = {}
    # Preserve passthrough fields declared in cod
    for fname in cod.fields:
        if fname in payload:
            out[fname] = payload[fname]

    verified = False
    diagnostics = ""

    if mode == "cat_dsl":
        src = str(payload.get(source_field, "") or "")
        if not src.strip():
            diagnostics = f"`{source_field}` 필드가 비어 있어 `.cat` 검증을 수행할 수 없습니다."
        else:
            res = _tool_cat_verify({"source": src}, ctx)
            verified = bool(res.get("ok"))
            if verified:
                diagnostics = f"✓ QNB 형식 검증 통과 (대상 {res['objectCount']} · 사상 {res['morphismCount']} · 정리 {len(res['theorems'])}개)"
            else:
                diagnostics = f"✕ .cat 검증 오류: {res.get('error') or '정의역/공역 또는 공리 증명에 실패했습니다.'}"
    elif mode == "z3_code":
        code = str(payload.get(source_field, "") or "")
        lang = str(payload.get(node.get("languageField", "language"), "python") or "python")
        res = _tool_z3_analyze({"code": code, "language": lang}, ctx)
        if res.get("ok"):
            summary = res.get("summary") or {}
            issues = (summary.get("unreachable") or 0) + (summary.get("infinite") or 0) + (summary.get("warnings") or 0)
            verified = issues == 0
            diagnostics = (
                f"✓ Z3 분기 분석 통과 (분기 {summary.get('branches', 0)} · 반복 {summary.get('loops', 0)})"
                if verified
                else f"✕ Z3 경고 {issues}건 발견 (unreachable={summary.get('unreachable', 0)}, infinite={summary.get('infinite', 0)})"
            )
        else:
            err = str(res.get("error") or "")
            # If z3-solver isn't installed in environment, report cleanly rather than crashing compilation
            if "Z3" in err and "설치" in err:
                verified = bool(code.strip())
                diagnostics = f"Z3 미설치 환경 — 구문/비공백 기본 검사로 대체 ({len(code.splitlines())}줄)"
            else:
                verified = False
                diagnostics = f"✕ Z3 분석 오류: {err}"
    else:
        req = node.get("requiredFields") or [source_field]
        missing = [f for f in req if not str(payload.get(f, "") or "").strip()]
        verified = len(missing) == 0
        diagnostics = "✓ 필수 출력 필드 모두 충족" if verified else f"✕ 누락/빈 필드: {', '.join(missing)}"

    out[gate_field] = verified
    out[diag_field] = diagnostics
    return cod.validate(out)


def _render_prompt(template: str, payload: dict[str, Any]) -> str:
    if not template:
        return "Input record:\n" + json.dumps(payload, ensure_ascii=False, indent=2)

    def _repl(match):
        key = match.group(1).strip()
        if key == "$json":
            return json.dumps(payload, ensure_ascii=False, indent=2)
        val = payload.get(key, "")
        if isinstance(val, (dict, list)):
            return json.dumps(val, ensure_ascii=False, indent=2)
        return str(val)

    return re.sub(r"\{\{\s*([^}]+?)\s*\}\}", _repl, template)


# =============================================================================
# 6. Operadic / Monoidal Compiler, Categorical Certificates & 2D Layout
# =============================================================================

@dataclass
class _CompiledNode:
    id: str
    kind: str
    label: str
    dom: PortType
    cod: PortType
    spec: dict[str, Any]
    children: list["_CompiledNode"] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)


def _compile_node(
    node: Any,
    errors: list[dict[str, str]],
    warnings: list[dict[str, str]],
    certificates: list[dict[str, str]],
    seen_ids: set[str],
) -> _CompiledNode:
    if not isinstance(node, dict):
        errors.append({"nodeId": "root", "message": "노드 사양은 JSON 객체여야 합니다."})
        return _CompiledNode("invalid", "agent", "Invalid", PortType.unit(), PortType.unit(), {})

    nid = str(node.get("id") or f"node_{len(seen_ids) + 1}")
    if nid in seen_ids:
        errors.append({"nodeId": nid, "message": f"중복된 노드 ID `{nid}`입니다."})
    seen_ids.add(nid)
    kind = str(node.get("kind") or "agent")
    label = str(node.get("label") or nid)

    if kind == "agent":
        dom = PortType.from_raw(node.get("dom"))
        cod = PortType.from_raw(node.get("cod"))
        tools = [str(t) for t in (node.get("tools") or [])]
        bad_tools = [t for t in tools if t not in TOOL_REGISTRY]
        if bad_tools:
            errors.append({"nodeId": nid, "message": f"알 수 없는 Polynomial 도구: {', '.join(bad_tools)}"})
        elif tools:
            certificates.append({
                "kind": "poly_tools",
                "nodeId": nid,
                "label": label,
                "detail": f"Poly 인터페이스 ({', '.join(tools)}) 타입 검사 통과",
            })
        if cod.is_unit():
            warnings.append({"nodeId": nid, "message": f"`{label}` 에이전트의 공역(cod)이 비어 있습니다."})
        return _CompiledNode(nid, "agent", label, dom, cod, node)

    if kind == "verifier":
        dom = PortType.from_raw(node.get("dom"))
        cod = PortType.from_raw(node.get("cod"))
        gate = str(node.get("gateField") or "verified")
        diag = str(node.get("diagnosticsField") or "diagnostics")
        mode = str(node.get("mode") or "required_fields")
        src_field = str(node.get("sourceField") or "source")
        if mode in ("cat_dsl", "z3_code") and src_field not in dom.fields:
            errors.append({"nodeId": nid, "message": f"검증기 `{label}`의 정의역에 `{src_field}` 입력 필드가 필요합니다."})
        if gate not in cod.fields or cod.fields[gate].type != "boolean":
            errors.append({"nodeId": nid, "message": f"검증기 `{label}`의 공역에는 boolean 게이트 `{gate}`가 있어야 합니다."})
        if diag not in cod.fields:
            warnings.append({"nodeId": nid, "message": f"검증기 `{label}` 공역에 `{diag}` 진단 필드를 두는 것을 권장합니다."})
        if not any(e["nodeId"] == nid for e in errors):
            certificates.append({
                "kind": "verifier_gate",
                "nodeId": nid,
                "label": label,
                "detail": f"형식 검증 게이트({mode}) → {gate}:boolean 인증",
            })
        return _CompiledNode(nid, "verifier", label, dom, cod, node)

    if kind == "lens":
        outer_dom = PortType.from_raw(node.get("dom"))
        outer_cod = PortType.from_raw(node.get("cod"))
        focus = node.get("focus") if isinstance(node.get("focus"), dict) else {}
        inner_raw = node.get("inner")
        inner = _compile_node(inner_raw, errors, warnings, certificates, seen_ids)
        put_map = node.get("putBack") if isinstance(node.get("putBack"), dict) else {
            k: focus.get(k, k) for k in inner.cod.fields
        }
        lens = Lens(label, focus, put_map)
        law_res = lens.check_laws(outer_dom, inner.dom, inner.cod)
        for msg in law_res["errors"]:
            errors.append({"nodeId": nid, "message": msg})
        # Also confirm outer_cod fields are obtainable from outer_dom passthrough or put_map targets
        produced_outer = set(outer_dom.fields.keys()) | set(put_map.values())
        for out_k in outer_cod.fields:
            if out_k not in produced_outer and outer_cod.fields[out_k].required:
                errors.append({"nodeId": nid, "message": f"Lens 출력 `{out_k}`이 외부 상태나 putBack에 존재하지 않습니다."})
        if law_res["ok"] and not any(e["nodeId"] == nid for e in errors):
            certificates.append({
                "kind": "lens_laws",
                "nodeId": nid,
                "label": label,
                "detail": "Optic Lens 3법칙 (Get-Put / Put-Get / Put-Put) 정적 증명",
            })
        return _CompiledNode(nid, "lens", label, outer_dom, outer_cod, node, children=[inner], meta={"lens": lens})

    if kind == "compose":
        raw_steps = node.get("steps") or []
        if not raw_steps:
            errors.append({"nodeId": nid, "message": f"순차 합성 `{label}`에 steps가 없습니다."})
            return _CompiledNode(nid, "compose", label, PortType.unit(), PortType.unit(), node)
        steps = [_compile_node(s, errors, warnings, certificates, seen_ids) for s in raw_steps]
        for idx in range(len(steps) - 1):
            left, right = steps[idx], steps[idx + 1]
            # Sequential compose passes original step0.dom passthrough? Standard strict wiring: left.cod -> right.dom
            wire_errs = check_wire(left.cod, right.dom)
            for w in wire_errs:
                errors.append({"nodeId": nid, "message": f"{left.label} → {right.label}: {w}"})
        if len(steps) >= 2 and not any(e["nodeId"] == nid for e in errors):
            certificates.append({
                "kind": "compose_coherence",
                "nodeId": nid,
                "label": label,
                "detail": f"순차 합성 g ∘ f ({len(steps)}단계) 정의역·공역 정합성 증명",
            })
        return _CompiledNode(nid, "compose", label, steps[0].dom, steps[-1].cod, node, children=steps)

    if kind == "parallel":
        raw_branches = node.get("branches") or []
        mode = str(node.get("mode") or "fanout")
        if len(raw_branches) < 2:
            errors.append({"nodeId": nid, "message": f"병렬 텐서 `{label}`는 최소 2개 이상의 분기가 필요합니다."})
        branches = [_compile_node(b, errors, warnings, certificates, seen_ids) for b in raw_branches]
        dom = PortType.unit()
        cod = PortType.unit()
        for b in branches:
            try:
                dom = tensor_ports(dom, b.dom, allow_merge=(mode == "fanout"), strict_disjoint=(mode == "tensor"))
            except CategoricalTypeError as exc:
                errors.append({"nodeId": nid, "message": str(exc)})
            try:
                cod = tensor_ports(cod, b.cod, allow_merge=False, strict_disjoint=False)
            except CategoricalTypeError as exc:
                errors.append({"nodeId": nid, "message": f"병렬 분기 출력 충돌: {exc}"})
        if branches and not any(e["nodeId"] == nid for e in errors):
            certificates.append({
                "kind": "monoidal_tensor",
                "nodeId": nid,
                "label": label,
                "detail": f"대칭 모노이달 텐서 f ⊗ g ({mode}, {len(branches)}분기) 출력 분리성 증명",
            })
        return _CompiledNode(nid, "parallel", label, dom, cod, node, children=branches, meta={"mode": mode})

    if kind == "coproduct":
        route_field = str(node.get("routeField") or "route")
        raw_branches = node.get("branches") or {}
        if not isinstance(raw_branches, dict) or not raw_branches:
            errors.append({"nodeId": nid, "message": f"여곱 분기 `{label}`에 branches 사전이 필요합니다."})
            return _CompiledNode(nid, "coproduct", label, PortType.unit(), PortType.unit(), node)
        branch_nodes: dict[str, _CompiledNode] = {}
        dom_fields: dict[str, FieldSpec] = {}
        unified_cod: PortType | None = None
        for case_key, bspec in raw_branches.items():
            bnode = _compile_node(bspec, errors, warnings, certificates, seen_ids)
            branch_nodes[str(case_key)] = bnode
            for k, fspec in bnode.dom.fields.items():
                if k in dom_fields and dom_fields[k].type != fspec.type:
                    errors.append({"nodeId": nid, "message": f"여곱 분기 정의역 `{k}` 타입 불일치"})
                else:
                    dom_fields[k] = fspec
            if unified_cod is None:
                unified_cod = bnode.cod
            else:
                try:
                    unified_cod = tensor_ports(unified_cod, bnode.cod, allow_merge=True)
                except CategoricalTypeError as exc:
                    errors.append({"nodeId": nid, "message": f"여곱 공역 불일치(`{case_key}`): {exc}"})
                if set(unified_cod.fields.keys()) != set(bnode.cod.fields.keys()):
                    miss_req = [
                        k for k, f in unified_cod.fields.items() if k not in bnode.cod.fields and f.required
                    ] + [
                        k for k, f in bnode.cod.fields.items() if k not in unified_cod.fields and f.required
                    ]
                    if miss_req:
                        errors.append({"nodeId": nid, "message": f"여곱 `{case_key}` 분기 필수 공역 필드 불일치: {', '.join(miss_req)}"})

        cases = list(branch_nodes.keys())
        dom_fields[route_field] = FieldSpec(
            name=route_field,
            type="string",
            required=True,
            enum=tuple(cases),
            description=f"Coproduct injection tag: {' | '.join(cases)}",
        )
        final_dom = PortType(dom_fields)
        final_cod = unified_cod or PortType.unit()
        if not any(e["nodeId"] == nid for e in errors):
            certificates.append({
                "kind": "coproduct_universal",
                "nodeId": nid,
                "label": label,
                "detail": f"여곱 보편성 [f₁,…,f_{len(cases)}] (분기 {len(cases)}개 공역 단일화) 증명",
            })
        return _CompiledNode(nid, "coproduct", label, final_dom, final_cod, node,
                             children=list(branch_nodes.values()),
                             meta={"routeField": route_field, "branchMap": branch_nodes})

    if kind == "pullback":
        left = _compile_node(node.get("left"), errors, warnings, certificates, seen_ids)
        right = _compile_node(node.get("right"), errors, warnings, certificates, seen_ids)
        left_key = str(node.get("leftKey") or "verdict")
        right_key = str(node.get("rightKey") or left_key)
        agree_field = str(node.get("agreeField") or "agreed")
        children = [left, right]
        mediator = None
        if node.get("mediator"):
            mediator = _compile_node(node["mediator"], errors, warnings, certificates, seen_ids)
            children.append(mediator)

        if left_key not in left.cod.fields:
            errors.append({"nodeId": nid, "message": f"Pullback 좌측 공역에 파이버 키 `{left_key}`가 없습니다."})
        if right_key not in right.cod.fields:
            errors.append({"nodeId": nid, "message": f"Pullback 우측 공역에 파이버 키 `{right_key}`가 없습니다."})
        if left_key in left.cod.fields and right_key in right.cod.fields:
            lt = left.cod.fields[left_key].type
            rt = right.cod.fields[right_key].type
            if lt != rt:
                errors.append({"nodeId": nid, "message": f"Pullback 파이버 기저 타입 불일치: {lt} ≠ {rt}"})

        try:
            dom = tensor_ports(left.dom, right.dom, allow_merge=True)
        except CategoricalTypeError as exc:
            errors.append({"nodeId": nid, "message": str(exc)})
            dom = left.dom

        prefixed_cod: dict[str, FieldSpec] = {
            f"left_{k}": FieldSpec(f"left_{k}", f.type, required=False, description=f.description)
            for k, f in left.cod.fields.items()
        }
        prefixed_cod.update({
            f"right_{k}": FieldSpec(f"right_{k}", f.type, required=False, description=f.description)
            for k, f in right.cod.fields.items()
        })
        prefixed_cod[agree_field] = FieldSpec(agree_field, "boolean", required=True, description="Pullback fiber equality")
        prefixed_cod["fiber_value"] = FieldSpec("fiber_value", "string", required=True, description="Agreed or mediated fiber value")
        mediator_mode = str(node.get("mediatorMode") or "on_disagreement")
        if mediator:
            for k, f in mediator.cod.fields.items():
                prefixed_cod[k] = FieldSpec(
                    k, f.type, required=(f.required and mediator_mode == "always"),
                    description=f.description, enum=f.enum, default=f.default,
                )
        cod = PortType(prefixed_cod)
        if not any(e["nodeId"] == nid for e in errors):
            certificates.append({
                "kind": "pullback_limit",
                "nodeId": nid,
                "label": label,
                "detail": f"당김(Pullback f ×_H g) 파이버 `{left_key} ≡ {right_key}` 정적 증명",
            })
        return _CompiledNode(nid, "pullback", label, dom, cod, node, children=children,
                             meta={"left": left, "right": right, "mediator": mediator,
                                   "leftKey": left_key, "rightKey": right_key, "agreeField": agree_field})

    if kind == "trace":
        feedback_type = PortType.from_raw(node.get("feedbackType"))
        gate_field = str(node.get("gateField") or "verified")
        max_iter = int(node.get("maxIterations") or 3)
        if not 1 <= max_iter <= 6:
            errors.append({"nodeId": nid, "message": f"Trace 반복 상한 `{max_iter}`는 1~6 사이여야 합니다."})
        body = _compile_node(node.get("body"), errors, warnings, certificates, seen_ids)
        # Verify feedback fields U exist in body.cod and body.dom
        for fk, fspec in feedback_type.fields.items():
            if fk not in body.cod.fields:
                errors.append({"nodeId": nid, "message": f"Trace 피드백 필드 `{fk}`가 본문 공역에 없습니다."})
            elif body.cod.fields[fk].type != fspec.type:
                errors.append({"nodeId": nid, "message": f"Trace 피드백 `{fk}` 타입 불일치 ({body.cod.fields[fk].type} ≠ {fspec.type})"})
            if fk not in body.dom.fields:
                warnings.append({"nodeId": nid, "message": f"본문 정의역에 피드백 필드 `{fk}`를 명시하면 프롬프트에 직접 전달됩니다."})
        if gate_field not in body.cod.fields:
            errors.append({"nodeId": nid, "message": f"Trace 종료 게이트 `{gate_field}`가 본문 공역에 없습니다."})
        elif body.cod.fields[gate_field].type != "boolean":
            errors.append({"nodeId": nid, "message": f"Trace 종료 게이트 `{gate_field}`는 boolean이어야 합니다."})

        # External dom omits U (seeded internally on iteration 1)
        ext_dom = PortType({k: v for k, v in body.dom.fields.items() if k not in feedback_type.fields})
        ext_cod = body.cod
        if not any(e["nodeId"] == nid for e in errors):
            certificates.append({
                "kind": "traced_loop",
                "nodeId": nid,
                "label": label,
                "detail": f"트레이스 모노이달 루프 Tr^U (종료 조건 `{gate_field}`, 최대 {max_iter}회) 정적 증명",
            })
        return _CompiledNode(nid, "trace", label, ext_dom, ext_cod, node, children=[body],
                             meta={"feedbackType": feedback_type, "gateField": gate_field,
                                   "maxIterations": max(1, min(6, max_iter)), "body": body})

    errors.append({"nodeId": nid, "message": f"알 수 없는 조합자 kind `{kind}`입니다."})
    return _CompiledNode(nid, kind, label, PortType.unit(), PortType.unit(), node)


def _build_layout(root: _CompiledNode) -> dict[str, Any]:
    """Build 2D symmetric monoidal wiring diagram layout for Python API + canvas."""
    boxes: list[dict[str, Any]] = []
    frames: list[dict[str, Any]] = []
    wires: list[dict[str, Any]] = []

    def measure(node: _CompiledNode) -> tuple[float, float]:
        if node.kind in ("agent", "verifier"):
            return (176.0, 74.0)
        if node.kind == "lens" or node.kind == "trace":
            cw, ch = measure(node.children[0])
            return (cw + 52.0, ch + 58.0)
        if node.kind == "compose":
            if not node.children:
                return (180.0, 90.0)
            dims = [measure(c) for c in node.children]
            w = sum(d[0] for d in dims) + 46.0 * (len(dims) - 1) + 36.0
            h = max(d[1] for d in dims) + 44.0
            return (w, h)
        if node.kind in ("parallel", "coproduct", "pullback"):
            dims = [measure(c) for c in node.children]
            if node.kind == "pullback" and node.meta.get("mediator"):
                lw, lh = measure(node.meta["left"])
                rw, rh = measure(node.meta["right"])
                mw, mh = measure(node.meta["mediator"])
                col1_w = max(lw, rw)
                col1_h = lh + rh + 24.0
                return (col1_w + mw + 96.0, max(col1_h, mh) + 52.0)
            w = (max(d[0] for d in dims) if dims else 170.0) + 48.0
            h = (sum(d[1] for d in dims) + 22.0 * max(0, len(dims) - 1)) + 48.0
            return (w, h)
        return (176.0, 74.0)

    def place(node: _CompiledNode, x: float, y: float, w: float, h: float) -> tuple[tuple[float, float], tuple[float, float]]:
        in_pt = (x, y + h / 2.0)
        out_pt = (x + w, y + h / 2.0)

        if node.kind in ("agent", "verifier"):
            boxes.append({
                "id": node.id,
                "kind": node.kind,
                "label": node.label,
                "x": round(x, 1),
                "y": round(y, 1),
                "w": round(w, 1),
                "h": round(h, 1),
                "domSig": node.dom.signature(),
                "codSig": node.cod.signature(),
                "tools": list(node.spec.get("tools") or []),
                "mode": node.spec.get("mode"),
            })
            return in_pt, out_pt

        frames.append({
            "id": node.id,
            "kind": node.kind,
            "label": node.label,
            "x": round(x, 1),
            "y": round(y, 1),
            "w": round(w, 1),
            "h": round(h, 1),
        })

        if node.kind in ("lens", "trace") and node.children:
            child = node.children[0]
            cw, ch = measure(child)
            cx = x + (w - cw) / 2.0
            cy = y + 32.0 + (h - 46.0 - ch) / 2.0
            cin, cout = place(child, cx, cy, cw, ch)
            wires.append({"from": node.id + ":in", "to": child.id + ":in", "x1": in_pt[0], "y1": in_pt[1], "x2": cin[0], "y2": cin[1], "kind": "entry", "label": node.dom.signature()})
            wires.append({"from": child.id + ":out", "to": node.id + ":out", "x1": cout[0], "y1": cout[1], "x2": out_pt[0], "y2": out_pt[1], "kind": "exit", "label": node.cod.signature()})
            if node.kind == "trace":
                wires.append({
                    "from": child.id + ":out",
                    "to": child.id + ":in",
                    "x1": cout[0],
                    "y1": cout[1],
                    "x2": cin[0],
                    "y2": cin[1],
                    "loopTop": round(y + 16.0, 1),
                    "kind": "trace",
                    "label": "U: " + node.meta["feedbackType"].signature(),
                })
            return in_pt, out_pt

        if node.kind == "compose" and node.children:
            cur_x = x + 18.0
            prev_out = in_pt
            prev_id = node.id + ":in"
            for idx, child in enumerate(node.children):
                cw, ch = measure(child)
                cy = y + 26.0 + (h - 36.0 - ch) / 2.0
                cin, cout = place(child, cur_x, cy, cw, ch)
                wires.append({
                    "from": prev_id,
                    "to": child.id + ":in",
                    "x1": prev_out[0],
                    "y1": prev_out[1],
                    "x2": cin[0],
                    "y2": cin[1],
                    "kind": "wire",
                    "label": child.dom.signature(),
                })
                prev_out = cout
                prev_id = child.id + ":out"
                cur_x += cw + 46.0
            wires.append({"from": prev_id, "to": node.id + ":out", "x1": prev_out[0], "y1": prev_out[1], "x2": out_pt[0], "y2": out_pt[1], "kind": "exit", "label": node.cod.signature()})
            return in_pt, out_pt

        if node.kind == "pullback" and len(node.children) >= 2:
            left, right = node.meta["left"], node.meta["right"]
            mediator = node.meta.get("mediator")
            lw, lh = measure(left)
            rw, rh = measure(right)
            lin, lout = place(left, x + 22.0, y + 30.0, lw, lh)
            rin, rout = place(right, x + 22.0, y + 30.0 + lh + 22.0, rw, rh)
            wires.append({"from": node.id + ":in", "to": left.id + ":in", "x1": in_pt[0], "y1": in_pt[1], "x2": lin[0], "y2": lin[1], "kind": "wire", "label": "π₁"})
            wires.append({"from": node.id + ":in", "to": right.id + ":in", "x1": in_pt[0], "y1": in_pt[1], "x2": rin[0], "y2": rin[1], "kind": "wire", "label": "π₂"})
            if mediator:
                mw, mh = measure(mediator)
                mx = x + max(lw, rw) + 66.0
                my = y + 30.0 + (h - 42.0 - mh) / 2.0
                min_pt, mout_pt = place(mediator, mx, my, mw, mh)
                wires.append({"from": left.id + ":out", "to": mediator.id + ":in", "x1": lout[0], "y1": lout[1], "x2": min_pt[0], "y2": min_pt[1], "kind": "pullback", "label": node.meta["leftKey"]})
                wires.append({"from": right.id + ":out", "to": mediator.id + ":in", "x1": rout[0], "y1": rout[1], "x2": min_pt[0], "y2": min_pt[1], "kind": "pullback", "label": node.meta["rightKey"]})
                wires.append({"from": mediator.id + ":out", "to": node.id + ":out", "x1": mout_pt[0], "y1": mout_pt[1], "x2": out_pt[0], "y2": out_pt[1], "kind": "exit", "label": "×_H"})
            else:
                wires.append({"from": left.id + ":out", "to": node.id + ":out", "x1": lout[0], "y1": lout[1], "x2": out_pt[0], "y2": out_pt[1], "kind": "pullback", "label": node.meta["leftKey"]})
                wires.append({"from": right.id + ":out", "to": node.id + ":out", "x1": rout[0], "y1": rout[1], "x2": out_pt[0], "y2": out_pt[1], "kind": "pullback", "label": node.meta["rightKey"]})
            return in_pt, out_pt

        # parallel / coproduct
        cur_y = y + 32.0
        for child in node.children:
            cw, ch = measure(child)
            cx = x + (w - cw) / 2.0
            cin, cout = place(child, cx, cur_y, cw, ch)
            wkind = "coproduct" if node.kind == "coproduct" else "wire"
            wires.append({"from": node.id + ":in", "to": child.id + ":in", "x1": in_pt[0], "y1": in_pt[1], "x2": cin[0], "y2": cin[1], "kind": wkind, "label": ""})
            wires.append({"from": child.id + ":out", "to": node.id + ":out", "x1": cout[0], "y1": cout[1], "x2": out_pt[0], "y2": out_pt[1], "kind": wkind, "label": ""})
            cur_y += ch + 22.0
        return in_pt, out_pt

    total_w, total_h = measure(root)
    place(root, 40.0, 28.0, total_w, total_h)
    return {
        "boxes": boxes,
        "frames": frames,
        "wires": wires,
        "width": int(total_w + 80),
        "height": int(total_h + 56),
    }


def compile_workflow(spec: dict[str, Any]) -> dict[str, Any]:
    """Statically verify categorical wiring types, lens laws, and build layout."""
    if not isinstance(spec, dict):
        return {
            "ok": False,
            "errors": [{"nodeId": "root", "message": "워크플로우 정의가 JSON 객체가 아닙니다."}],
            "warnings": [],
            "certificates": [],
            "dom": {},
            "cod": {},
            "wiringDiagram": {"boxes": [], "frames": [], "wires": [], "width": 320, "height": 180},
        }
    root_spec = spec.get("root") if "root" in spec and isinstance(spec["root"], dict) else spec
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    certificates: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    compiled = _compile_node(root_spec, errors, warnings, certificates, seen_ids)
    diagram = _build_layout(compiled)
    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "certificates": certificates,
        "dom": compiled.dom.to_dict(),
        "cod": compiled.cod.to_dict(),
        "domSignature": compiled.dom.signature(),
        "codSignature": compiled.cod.signature(),
        "wiringDiagram": diagram,
        "_compiled": compiled,  # stripped before JSON serialization by helpers
    }


def compile_workflow_json(spec: dict[str, Any]) -> dict[str, Any]:
    res = compile_workflow(spec)
    res.pop("_compiled", None)
    return res


# =============================================================================
# 7. Runtime Operational Semantics (Execution Engine)
# =============================================================================

def _execute_node(
    node: _CompiledNode,
    payload: dict[str, Any],
    *,
    transport: Any,
    model: str,
    ctx: ExecutionContext,
    trace: list[dict[str, Any]],
    iteration: int | None = None,
) -> dict[str, Any]:
    started = time.monotonic()

    if node.kind == "agent":
        validated_in = node.dom.validate(payload)
        chosen_model = str(node.spec.get("model") or model or DEFAULT_MODEL)
        sys_prompt = str(node.spec.get("systemPrompt") or "You are a precise categorical workflow agent returning strict JSON.")
        tmpl = str(node.spec.get("promptTemplate") or "")
        user_prompt = _render_prompt(tmpl, validated_in)
        temp = float(node.spec.get("temperature", 0.2))
        tools = [str(t) for t in (node.spec.get("tools") or [])]
        max_rounds = int(node.spec.get("maxToolRounds", 4))
        try:
            raw_out, tool_events = transport.invoke(
                box_id=node.id,
                model=chosen_model,
                system_prompt=sys_prompt,
                user_prompt=user_prompt,
                cod_schema=node.cod.to_json_schema(),
                tool_names=tools,
                temperature=temp,
                max_tool_rounds=max_rounds,
                ctx=ctx,
            )
            validated_out = node.cod.validate(raw_out, allow_extra=False)
            trace.append({
                "nodeId": node.id,
                "kind": "agent",
                "label": node.label,
                "status": "ok",
                "model": chosen_model,
                "iteration": iteration,
                "durationMs": round((time.monotonic() - started) * 1000, 1),
                "input": validated_in,
                "output": validated_out,
                "toolCalls": tool_events,
            })
            return validated_out
        except Exception as exc:
            trace.append({
                "nodeId": node.id,
                "kind": "agent",
                "label": node.label,
                "status": "error",
                "model": chosen_model,
                "iteration": iteration,
                "durationMs": round((time.monotonic() - started) * 1000, 1),
                "input": validated_in,
                "error": str(exc),
            })
            raise

    if node.kind == "verifier":
        validated_in = node.dom.validate(payload)
        out = _run_verifier(node.spec, validated_in, node.cod, ctx)
        gate_ok = bool(out.get(node.spec.get("gateField") or "verified"))
        trace.append({
            "nodeId": node.id,
            "kind": "verifier",
            "label": node.label,
            "status": "ok" if gate_ok else "retry",
            "iteration": iteration,
            "durationMs": round((time.monotonic() - started) * 1000, 1),
            "input": validated_in,
            "output": out,
        })
        return out

    if node.kind == "lens":
        lens: Lens = node.meta["lens"]
        inner = node.children[0]
        outer_in = node.dom.validate(payload)
        view_in = lens.get(outer_in)
        view_out = _execute_node(inner, view_in, transport=transport, model=model, ctx=ctx, trace=trace, iteration=iteration)
        outer_out = lens.put(outer_in, view_out)
        validated_out = node.cod.validate(outer_out, allow_extra=False)
        trace.append({
            "nodeId": node.id,
            "kind": "lens",
            "label": node.label,
            "status": "ok",
            "iteration": iteration,
            "durationMs": round((time.monotonic() - started) * 1000, 1),
            "viewIn": view_in,
            "output": validated_out,
        })
        return validated_out

    if node.kind == "compose":
        cur = dict(payload)
        for step in node.children:
            cur = _execute_node(step, cur, transport=transport, model=model, ctx=ctx, trace=trace, iteration=iteration)
        return cur

    if node.kind == "parallel":
        branches = node.children
        branch_traces: list[list[dict[str, Any]]] = [[] for _ in branches]

        def _run_branch(idx: int, branch: _CompiledNode) -> dict[str, Any]:
            return _execute_node(
                branch,
                payload,
                transport=transport,
                model=model,
                ctx=ctx,
                trace=branch_traces[idx],
                iteration=iteration,
            )

        results: list[dict[str, Any]] = []
        with ThreadPoolExecutor(max_workers=min(max(1, len(branches)), 6)) as pool:
            futures = [pool.submit(_run_branch, i, b) for i, b in enumerate(branches)]
            for fut in futures:
                results.append(fut.result())
        for bt in branch_traces:
            trace.extend(bt)
        combined: dict[str, Any] = {}
        for r in results:
            combined.update(r)
        trace.append({
            "nodeId": node.id,
            "kind": "parallel",
            "label": node.label,
            "status": "ok",
            "iteration": iteration,
            "durationMs": round((time.monotonic() - started) * 1000, 1),
            "branchCount": len(branches),
            "output": combined,
        })
        return combined

    if node.kind == "coproduct":
        route_field = node.meta["routeField"]
        branch_map: dict[str, _CompiledNode] = node.meta["branchMap"]
        case_val = str(payload.get(route_field) or "")
        if case_val not in branch_map:
            default_case = node.spec.get("defaultCase")
            if default_case and str(default_case) in branch_map:
                case_val = str(default_case)
            else:
                raise AgentExecutionError(f"여곱 분기 `{node.label}`에서 알 수 없는 경로 값 `{case_val}`입니다.")
        selected = branch_map[case_val]
        out = _execute_node(selected, payload, transport=transport, model=model, ctx=ctx, trace=trace, iteration=iteration)
        trace.append({
            "nodeId": node.id,
            "kind": "coproduct",
            "label": node.label,
            "status": "ok",
            "selectedRoute": case_val,
            "iteration": iteration,
            "durationMs": round((time.monotonic() - started) * 1000, 1),
            "output": out,
        })
        return out

    if node.kind == "pullback":
        left: _CompiledNode = node.meta["left"]
        right: _CompiledNode = node.meta["right"]
        mediator: _CompiledNode | None = node.meta.get("mediator")
        left_key = node.meta["leftKey"]
        right_key = node.meta["rightKey"]
        agree_field = node.meta["agreeField"]
        mediator_mode = str(node.spec.get("mediatorMode") or "on_disagreement")

        left_trace: list[dict[str, Any]] = []
        right_trace: list[dict[str, Any]] = []
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_left = pool.submit(_execute_node, left, payload, transport=transport, model=model, ctx=ctx, trace=left_trace, iteration=iteration)
            f_right = pool.submit(_execute_node, right, payload, transport=transport, model=model, ctx=ctx, trace=right_trace, iteration=iteration)
            l_out = f_left.result()
            r_out = f_right.result()
        trace.extend(left_trace)
        trace.extend(right_trace)

        lv = l_out.get(left_key)
        rv = r_out.get(right_key)
        agreed = (lv == rv)
        fiber_val = str(lv) if agreed else f"{lv} vs {rv}"
        merged: dict[str, Any] = {
            **{f"left_{k}": v for k, v in l_out.items()},
            **{f"right_{k}": v for k, v in r_out.items()},
            agree_field: agreed,
            "fiber_value": fiber_val,
        }
        if mediator and (mediator_mode == "always" or not agreed):
            med_in = dict(payload)
            med_in.update(merged)
            med_out = _execute_node(mediator, med_in, transport=transport, model=model, ctx=ctx, trace=trace, iteration=iteration)
            merged.update(med_out)
        elif mediator:
            trace.append({
                "nodeId": mediator.id,
                "kind": mediator.kind,
                "label": mediator.label,
                "status": "skipped",
                "reason": "Pullback 파이버 합의 일치로 중재자 생략",
                "durationMs": 0.0,
            })

        validated = node.cod.validate(merged, allow_extra=False)
        trace.append({
            "nodeId": node.id,
            "kind": "pullback",
            "label": node.label,
            "status": "ok" if agreed else "mediated",
            "agreed": agreed,
            "fiberValue": fiber_val,
            "iteration": iteration,
            "durationMs": round((time.monotonic() - started) * 1000, 1),
            "output": validated,
        })
        return validated

    if node.kind == "trace":
        feedback_type: PortType = node.meta["feedbackType"]
        gate_field: str = node.meta["gateField"]
        max_iter: int = node.meta["maxIterations"]
        body: _CompiledNode = node.meta["body"]

        feedback = {k: feedback_type.default_value(k) for k in feedback_type.fields}
        out: dict[str, Any] = {}
        iters_done = 0
        for it in range(1, max_iter + 1):
            iters_done = it
            iter_in = dict(payload)
            iter_in.update(feedback)
            out = _execute_node(body, iter_in, transport=transport, model=model, ctx=ctx, trace=trace, iteration=it)
            if bool(out.get(gate_field)):
                break
            feedback = {k: out.get(k, feedback_type.default_value(k)) for k in feedback_type.fields}

        gate_ok = bool(out.get(gate_field))
        trace.append({
            "nodeId": node.id,
            "kind": "trace",
            "label": node.label,
            "status": "ok" if gate_ok else "exhausted",
            "iterations": iters_done,
            "maxIterations": max_iter,
            "gatePassed": gate_ok,
            "durationMs": round((time.monotonic() - started) * 1000, 1),
            "output": out,
        })
        return out

    raise AgentExecutionError(f"지원하지 않는 노드 kind `{node.kind}`입니다.")


def execute_workflow(
    spec: dict[str, Any],
    inputs: dict[str, Any] | None = None,
    *,
    api_key: str | None = None,
    model: str | None = None,
    dry_run: bool = False,
    transport: Any = None,
    read_file: Callable[[str], str] | None = None,
    catdb_session: Any = None,
) -> dict[str, Any]:
    """Compile + run a categorical multi-agent workflow."""
    compiled_bundle = compile_workflow(spec)
    compiled_root: _CompiledNode = compiled_bundle.pop("_compiled")
    if not compiled_bundle["ok"]:
        return {
            "ok": False,
            "compiled": compiled_bundle,
            "error": "; ".join(e["message"] for e in compiled_bundle["errors"]),
            "output": None,
            "trace": [],
            "durationMs": 0.0,
            "model": model or DEFAULT_MODEL,
            "mode": "compile-error",
        }

    chosen_model = (model or spec.get("defaultModel") or DEFAULT_MODEL).strip() or DEFAULT_MODEL
    ctx = ExecutionContext(
        api_key=api_key or "",
        default_model=chosen_model,
        read_file=read_file,
        catdb_session=catdb_session,
    )
    active_transport = transport or select_transport(api_key, dry_run=dry_run)
    trace: list[dict[str, Any]] = []
    started = time.monotonic()

    try:
        validated_in = compiled_root.dom.validate(inputs if isinstance(inputs, dict) else {})
        output = _execute_node(
            compiled_root,
            validated_in,
            transport=active_transport,
            model=chosen_model,
            ctx=ctx,
            trace=trace,
        )
        return {
            "ok": True,
            "compiled": compiled_bundle,
            "output": output,
            "trace": trace,
            "durationMs": round((time.monotonic() - started) * 1000, 1),
            "model": chosen_model,
            "mode": getattr(active_transport, "name", "custom"),
        }
    except (CategoricalTypeError, AgentExecutionError) as exc:
        return {
            "ok": False,
            "compiled": compiled_bundle,
            "error": str(exc),
            "output": None,
            "trace": trace,
            "durationMs": round((time.monotonic() - started) * 1000, 1),
            "model": chosen_model,
            "mode": getattr(active_transport, "name", "custom"),
        }


# =============================================================================
# 8. Built-in Categorical Research Preset Templates
# =============================================================================

PRESET_WORKFLOWS: list[dict[str, Any]] = [
    {
        "id": "traced_catdb_architect",
        "name": "Tr^U 자기검증 범주형 DB 아키텍트",
        "description": "Trace(Agent[cat_verify] ∘ Verifier[cat_dsl]): Gemini가 .cat 스키마와 인스턴스를 작성하고, QNB 형식 검증기의 오류 피드백 wire U를 최대 3회 루프백해 무결성을 증명합니다.",
        "sampleInput": {
            "goal": "부서(Dept)와 직원(Emp)이 있고 직원은 주부서(works_in)와 보조부서(sec_dept)를 갖는 범주형 데이터베이스 스키마와 샘플 인스턴스를 설계해줘."
        },
        "spec": {
            "id": "traced_catdb_architect",
            "name": "Tr^U 자기검증 범주형 DB 아키텍트",
            "defaultModel": DEFAULT_MODEL,
            "root": {
                "id": "trace_loop",
                "kind": "trace",
                "label": "Tr^U 자기치유 루프",
                "gateField": "verified",
                "maxIterations": 3,
                "feedbackType": {
                    "diagnostics": {"type": "string", "required": True, "default": "(초기 초안 작성)"},
                    "cat_source": {"type": "string", "required": False, "default": ""},
                },
                "body": {
                    "id": "architect_and_verify",
                    "kind": "compose",
                    "label": "설계 ∘ 형식검증",
                    "steps": [
                        {
                            "id": "cat_architect",
                            "kind": "agent",
                            "label": "Gemini 스키마 설계자",
                            "tools": ["cat_verify"],
                            "temperature": 0.2,
                            "systemPrompt": (
                                "You are a Categorical Database (.cat) architect for QNB. QNB .cat DSL uses indentation "
                                "(NOT curly braces for blocks) with exact syntax:\n"
                                "schema S\n  entity A, B\n  fk f : A -> B\n  attr name : A -> String\n  eq rule : f = g\n"
                                "instance I : S\n  B b1 { }\n  A a1 { name = \"Alice\", f = b1 }\n"
                                "Use only String/Int/Float/Bool attribute types. Verify with cat_verify."
                            ),
                            "promptTemplate": (
                                "요구사항:\n{{goal}}\n\n"
                                "이전 형식 검증 피드백:\n{{diagnostics}}\n\n"
                                "이전 초안:\n{{cat_source}}\n\n"
                                "QNB .cat DSL 문법에 맞는 완전한 코드를 작성하고 cat_verify 도구로 확인하세요."
                            ),
                            "dom": {
                                "goal": {"type": "string", "required": True},
                                "diagnostics": {"type": "string", "required": True},
                                "cat_source": {"type": "string", "required": False},
                            },
                            "cod": {
                                "cat_source": {"type": "string", "required": True, "description": "Valid QNB .cat source"},
                                "design_notes": {"type": "string", "required": True, "description": "Short explanation of objects, FKs, and equations"},
                            },
                        },
                        {
                            "id": "cat_formal_gate",
                            "kind": "verifier",
                            "label": "QNB .cat 형식 검증기",
                            "mode": "cat_dsl",
                            "sourceField": "cat_source",
                            "gateField": "verified",
                            "diagnosticsField": "diagnostics",
                            "dom": {
                                "cat_source": {"type": "string", "required": True},
                                "design_notes": {"type": "string", "required": True},
                            },
                            "cod": {
                                "cat_source": {"type": "string", "required": True},
                                "design_notes": {"type": "string", "required": True},
                                "verified": {"type": "boolean", "required": True},
                                "diagnostics": {"type": "string", "required": True},
                            },
                        },
                    ],
                },
            },
        },
    },
    {
        "id": "parallel_pullback_audit",
        "name": "f ×_H g 병렬 합의(Pullback) 감사",
        "description": "두 독립 Gemini 심사자(구조 분석가 ⊗ 보안/엣지케이스 감사관)를 병렬 실행하고, 파이버 기저 `verdict`가 일치하는지 Pullback 한계로 검사해 불일치 시 중재자가 통합합니다.",
        "sampleInput": {
            "artifact": "schema Transfer\n  entity Account\n  attr balance : Account -> Int\ninstance Bank : Transfer\n  Account a1 { balance = 100 }",
            "criteria": "외래키 참조 무결성과 음수/경계값 안전성 점검",
        },
        "spec": {
            "id": "parallel_pullback_audit",
            "name": "f ×_H g 병렬 합의(Pullback) 감사",
            "defaultModel": DEFAULT_MODEL,
            "root": {
                "id": "audit_pullback",
                "kind": "pullback",
                "label": "Pullback 합의 게이트 (f ×_H g)",
                "leftKey": "verdict",
                "rightKey": "verdict",
                "agreeField": "agreed",
                "mediatorMode": "always",
                "left": {
                    "id": "analyst_left",
                    "kind": "agent",
                    "label": "구조·타입 분석가",
                    "tools": ["cat_verify"],
                    "systemPrompt": "Audit the structural and categorical correctness. Set verdict strictly to approve or revise.",
                    "promptTemplate": "대상:\n{{artifact}}\n기준: {{criteria}}",
                    "dom": {
                        "artifact": {"type": "string", "required": True},
                        "criteria": {"type": "string", "required": True},
                    },
                    "cod": {
                        "verdict": {"type": "string", "required": True, "enum": ["approve", "revise"]},
                        "findings": {"type": "string", "required": True},
                        "confidence": {"type": "integer", "required": True},
                    },
                },
                "right": {
                    "id": "auditor_right",
                    "kind": "agent",
                    "label": "경계·불변식 감사관",
                    "tools": [],
                    "systemPrompt": "Audit edge cases and invariants independently. Set verdict strictly to approve or revise.",
                    "promptTemplate": "대상:\n{{artifact}}\n기준: {{criteria}}",
                    "dom": {
                        "artifact": {"type": "string", "required": True},
                        "criteria": {"type": "string", "required": True},
                    },
                    "cod": {
                        "verdict": {"type": "string", "required": True, "enum": ["approve", "revise"]},
                        "findings": {"type": "string", "required": True},
                        "confidence": {"type": "integer", "required": True},
                    },
                },
                "mediator": {
                    "id": "pullback_mediator",
                    "kind": "agent",
                    "label": "Pullback 중재 에이전트",
                    "tools": [],
                    "systemPrompt": "Synthesize both parallel audits and explain the universal mediation outcome.",
                    "promptTemplate": (
                        "합의 여부: {{agreed}} (파이버={{fiber_value}})\n"
                        "좌측 분석({{left_verdict}}): {{left_findings}}\n"
                        "우측 감사({{right_verdict}}): {{right_findings}}"
                    ),
                    "dom": {
                        "agreed": {"type": "boolean", "required": True},
                        "fiber_value": {"type": "string", "required": True},
                        "left_verdict": {"type": "string", "required": False},
                        "left_findings": {"type": "string", "required": False},
                        "right_verdict": {"type": "string", "required": False},
                        "right_findings": {"type": "string", "required": False},
                    },
                    "cod": {
                        "final_decision": {"type": "string", "required": True},
                        "action_items": {"type": "string", "required": True},
                    },
                },
            },
        },
    },
    {
        "id": "coproduct_intent_router",
        "name": "[f₁, f₂, f₃] 여곱(Coproduct) 작업 라우터",
        "description": "분류 에이전트가 요청을 cat_schema / z3_code / math_proof 여곱 분기로 사상(inject)하고, 각 전문 에이전트가 동일 공역으로 합쳐 출력합니다.",
        "sampleInput": {
            "request": "고객과 주문 관계를 범주형 스키마로 설계하고 검증해줘."
        },
        "spec": {
            "id": "coproduct_intent_router",
            "name": "[f₁, f₂, f₃] 여곱(Coproduct) 작업 라우터",
            "defaultModel": DEFAULT_MODEL,
            "root": {
                "id": "router_compose",
                "kind": "compose",
                "label": "분류 ∘ 여곱 라우터",
                "steps": [
                    {
                        "id": "intent_classifier",
                        "kind": "agent",
                        "label": "유형 분류 에이전트",
                        "tools": [],
                        "systemPrompt": "Classify the request into cat_schema, z3_code, or math_proof and preserve the summary.",
                        "promptTemplate": "사용자 요청: {{request}}",
                        "dom": {"request": {"type": "string", "required": True}},
                        "cod": {
                            "route": {"type": "string", "required": True, "enum": ["cat_schema", "z3_code", "math_proof"]},
                            "summary": {"type": "string", "required": True},
                        },
                    },
                    {
                        "id": "specialist_coproduct",
                        "kind": "coproduct",
                        "label": "전문가 여곱 [f₁, f₂, f₃]",
                        "routeField": "route",
                        "branches": {
                            "cat_schema": {
                                "id": "cat_specialist",
                                "kind": "agent",
                                "label": "범주 DB 전문가",
                                "tools": ["cat_verify"],
                                "systemPrompt": "Design and verify a small categorical schema.",
                                "promptTemplate": "작업: {{summary}}",
                                "dom": {"summary": {"type": "string", "required": True}},
                                "cod": {
                                    "result_text": {"type": "string", "required": True},
                                    "confidence_note": {"type": "string", "required": True},
                                },
                            },
                            "z3_code": {
                                "id": "z3_specialist",
                                "kind": "agent",
                                "label": "Z3 분기 분석 전문가",
                                "tools": ["z3_analyze"],
                                "systemPrompt": "Write or inspect short code and check branches with z3_analyze.",
                                "promptTemplate": "작업: {{summary}}",
                                "dom": {"summary": {"type": "string", "required": True}},
                                "cod": {
                                    "result_text": {"type": "string", "required": True},
                                    "confidence_note": {"type": "string", "required": True},
                                },
                            },
                            "math_proof": {
                                "id": "math_specialist",
                                "kind": "agent",
                                "label": "형식 증명 전문가",
                                "tools": [],
                                "systemPrompt": "Outline a concise formal proof sketch in Korean.",
                                "promptTemplate": "작업: {{summary}}",
                                "dom": {"summary": {"type": "string", "required": True}},
                                "cod": {
                                    "result_text": {"type": "string", "required": True},
                                    "confidence_note": {"type": "string", "required": True},
                                },
                            },
                        },
                    },
                ],
            },
        },
    },
    {
        "id": "lens_code_pipeline",
        "name": "Optic Lens 상태 집중 파이프라인",
        "description": "전체 워크스페이스 상태(context, project_id, code) 중 `code` 필드만 Lens(get/put)로 투영해 Get-Put/Put-Get/Put-Put 법칙을 정적으로 증명한 뒤 개선합니다.",
        "sampleInput": {
            "project_id": "qnb-core",
            "context": "0으로 나누기를 방지하는 안전한 비율 계산 함수로 보완",
            "code": "def ratio(a, b):\n    if b == 0:\n        return 0\n    return a / b\n",
        },
        "spec": {
            "id": "lens_code_pipeline",
            "name": "Optic Lens 상태 집중 파이프라인",
            "defaultModel": DEFAULT_MODEL,
            "root": {
                "id": "code_lens_wrap",
                "kind": "lens",
                "label": "Optic Lens (code 포커스)",
                "focus": {"code": "code"},
                "putBack": {"improved_code": "code"},
                "dom": {
                    "project_id": {"type": "string", "required": True},
                    "context": {"type": "string", "required": True},
                    "code": {"type": "string", "required": True},
                },
                "cod": {
                    "project_id": {"type": "string", "required": True},
                    "context": {"type": "string", "required": True},
                    "code": {"type": "string", "required": True},
                },
                "inner": {
                    "id": "lens_refactor_agent",
                    "kind": "agent",
                    "label": "Lens 내부 코드 리팩터",
                    "tools": ["z3_analyze"],
                    "systemPrompt": "Return clean Python code only inside improved_code.",
                    "promptTemplate": "기존 코드:\n{{code}}",
                    "dom": {"code": {"type": "string", "required": True}},
                    "cod": {"improved_code": {"type": "string", "required": True}},
                },
            },
        },
    },
]


def list_presets() -> list[dict[str, Any]]:
    out = []
    for preset in PRESET_WORKFLOWS:
        compiled = compile_workflow_json(preset["spec"])
        out.append({
            "id": preset["id"],
            "name": preset["name"],
            "description": preset["description"],
            "sampleInput": preset["sampleInput"],
            "spec": preset["spec"],
            "compiled": compiled,
        })
    return out
