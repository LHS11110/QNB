"""Categorical databases for `.cat` sources.

A schema is a finitely presented category: entities are objects, foreign keys are morphisms
between entities, attributes are morphisms into a type (String, Int, Float, Bool), and path
equations are commutativity constraints. An instance is a Set-valued functor on the schema:
one table per entity whose rows are sent along each foreign key. Mappings are functors between
schemas and drive the data migrations Δ (pullback) and Σ (left pushforward, computed by a chase).

This module only checks and computes. Instances declared ``in <database>`` become a plan that
:mod:`qnb.catdb_store` materializes as real tables in the separately configured database.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field

from . import category as cat

IDENT = r"[A-Za-z_][A-Za-z0-9_']*"
_IDENT_RE = re.compile(rf"^{IDENT}$")
TYPES = ("String", "Int", "Float", "Bool")
DB_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,23}$")
BLOCK_KEYWORDS = ("schema", "instance", "mapping", "database", "drop")
RESERVED_COLUMNS = ("id",)
MAX_ROWS = 20000
MAX_CHASE = 5000
MAX_PREVIEW_ROWS = 100
INT_MIN, INT_MAX = -(2 ** 63), 2 ** 63 - 1


class CatDBError(ValueError):
    def __init__(self, message, line=None):
        super().__init__(message)
        self.line = line


# --------------------------------------------------------------------------- source blocks

def strip_comment(text: str) -> str:
    """Drop a trailing `--` comment that is not inside a double-quoted string."""
    quoted = escaped = False
    for i, ch in enumerate(text):
        if quoted:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                quoted = False
        elif ch == '"':
            quoted = True
        elif ch == "-" and text.startswith("--", i):
            return text[:i].rstrip()
    return text.rstrip()


def split_blocks(lines):
    """Find database statements and their indented bodies.

    Returns ``({header_line: (header, [(line, text), ...])}, consumed_body_lines)``. Comment
    handling mirrors the `.cat` line loop so both agree on which lines are code.
    """
    blocks, consumed = {}, set()
    in_comment = False
    current = None
    for idx, raw in enumerate(lines, start=1):
        stripped = raw.strip()
        if in_comment:
            if "-/" in stripped:
                in_comment = False
            continue
        if stripped.startswith("/-"):
            if "-/" not in stripped[2:]:
                in_comment = True
            continue
        code = strip_comment(raw)
        if not code.strip():
            continue
        indent = len(code) - len(code.lstrip())
        if current is not None and indent > current[1]:
            blocks[current[0]][1].append((idx, code.strip()))
            consumed.add(idx)
            continue
        current = None
        word = code.strip().split(None, 1)[0]
        if word in BLOCK_KEYWORDS:
            blocks[idx] = (code.strip(), [])
            current = (idx, indent)
    return blocks, consumed


# --------------------------------------------------------------------------- model

@dataclass
class Equation:
    name: str
    entity: str
    lhs: list
    rhs: list
    text: str


@dataclass
class Schema:
    name: str
    line: int
    entities: list = field(default_factory=list)
    fks: dict = field(default_factory=dict)      # name -> (source entity, target entity)
    attrs: dict = field(default_factory=dict)    # name -> (source entity, type)
    equations: list = field(default_factory=list)
    env: dict = field(default_factory=cat.new_env)

    def outgoing(self, entity):
        return [f for f, (src, _) in self.fks.items() if src == entity]

    def columns(self, entity):
        cols = [{"name": f, "kind": "fk", "target": dst} for f, (src, dst) in self.fks.items() if src == entity]
        cols += [{"name": a, "kind": "attr", "type": ty} for a, (src, ty) in self.attrs.items() if src == entity]
        return cols

    def to_json(self):
        return {
            "name": self.name,
            "entities": list(self.entities),
            "fks": {k: list(v) for k, v in self.fks.items()},
            "attrs": {k: list(v) for k, v in self.attrs.items()},
            "equations": [
                {"name": e.name, "entity": e.entity, "lhs": e.lhs, "rhs": e.rhs, "text": e.text}
                for e in self.equations
            ],
        }

    def signature(self):
        data = self.to_json()
        return {k: data[k] for k in ("entities", "fks", "attrs")}


@dataclass
class Mapping:
    name: str
    line: int
    source: Schema
    target: Schema
    entities: dict = field(default_factory=dict)  # S entity -> T entity
    fks: dict = field(default_factory=dict)       # S fk -> T path
    attrs: dict = field(default_factory=dict)     # S attr -> T path ending in an attribute
    warnings: list = field(default_factory=list)

    def image(self, path):
        out = []
        for step in path:
            out.extend(self.fks[step] if step in self.fks else self.attrs[step])
        return out

    def to_json(self):
        return {
            "name": self.name, "source": self.source.name, "target": self.target.name,
            "entities": dict(self.entities), "fks": dict(self.fks), "attrs": dict(self.attrs),
            "warnings": list(self.warnings),
        }


@dataclass
class Instance:
    name: str
    schema: Schema
    rows: dict                      # entity -> {row id -> {column -> value}}
    line: int
    origin: str = "literal"
    database: str | None = None
    row_lines: dict = field(default_factory=dict)

    def count(self):
        return sum(len(r) for r in self.rows.values())


# --------------------------------------------------------------------------- paths

def _term_path(term, schema, line):
    if isinstance(term, cat.MorphId):
        return []
    if isinstance(term, cat.MorphVar) and term.arg is None:
        return [term.name]
    if isinstance(term, cat.MorphComp):
        return _term_path(term.right, schema, line) + _term_path(term.left, schema, line)
    raise CatDBError(f"스키마 `{schema.name}`의 경로에는 외래 키·속성 합성(`∘`)과 `id(...)`만 쓸 수 있습니다.", line)


def parse_path(text, schema, line):
    """Parse a composite like `name ∘ manager` and return (path, domain, codomain)."""
    try:
        term = cat.parse_morph_expr(text, schema.env)
        dom, cod, _ = cat.infer_morphism(term, schema.env)
    except (cat.ParseError, cat.CatTypeError) as exc:
        raise CatDBError(f"스키마 `{schema.name}` 경로 `{text.strip()}`: {exc}", line) from exc
    return _term_path(term, schema, line), dom.name, cod.name


def format_path(path, start=None):
    if not path:
        return f"id({start})" if start else "id"
    return " ∘ ".join(reversed(path))


def eval_path(inst: Instance, entity, row_id, path):
    """Follow foreign keys from a row; an attribute (always last) yields its value."""
    schema = inst.schema
    current, ent = row_id, entity
    for step in path:
        if step in schema.fks:
            current = inst.rows[ent][current][step]
            ent = schema.fks[step][1]
        else:
            return ("value", inst.rows[ent][current].get(step))
    return ("row", current)


# --------------------------------------------------------------------------- values

_ROW_RE = re.compile(rf'^({IDENT})\s+("(?:[^"\\]|\\.)*"|[A-Za-z0-9_][A-Za-z0-9_\'.:-]*)\s*(.*)$')
_FIELD_RE = re.compile(rf'\s*({IDENT})\s*=\s*("(?:[^"\\]|\\.)*"|[^,\s}}]+)\s*(?:,|$)')


def _unquote(token, line):
    if token.startswith('"'):
        try:
            return json.loads(token)
        except json.JSONDecodeError as exc:
            raise CatDBError(f"문자열 `{token}`을 해석할 수 없습니다.", line) from exc
    return token


def coerce(value_token, ty, column, line):
    if value_token == "null":
        return None
    if ty == "String":
        if not value_token.startswith('"'):
            raise CatDBError(f"`{column}` : String 값은 큰따옴표로 감싸야 합니다 (`{value_token}`).", line)
        return _unquote(value_token, line)
    if value_token.startswith('"'):
        raise CatDBError(f"`{column}` : {ty} 값에 문자열 `{value_token}`을 넣었습니다.", line)
    if ty == "Int":
        if not re.fullmatch(r"[+-]?\d+", value_token):
            raise CatDBError(f"`{column}` : Int 값이 아닙니다 (`{value_token}`).", line)
        number = int(value_token)
        if not INT_MIN <= number <= INT_MAX:
            raise CatDBError(f"`{column}` : Int 범위(64비트)를 벗어났습니다.", line)
        return number
    if ty == "Float":
        try:
            number = float(value_token)
        except ValueError:
            raise CatDBError(f"`{column}` : Float 값이 아닙니다 (`{value_token}`).", line) from None
        if not math.isfinite(number):
            raise CatDBError(f"`{column}` : 유한한 Float 값만 저장할 수 있습니다.", line)
        return number
    if value_token not in ("true", "false"):
        raise CatDBError(f"`{column}` : Bool 값은 true 또는 false 입니다 (`{value_token}`).", line)
    return value_token == "true"


def _value_ok(value, ty):
    if value is None:
        return True
    if ty == "String":
        return isinstance(value, str)
    if ty == "Bool":
        return isinstance(value, bool)
    if ty == "Int":
        return isinstance(value, int) and not isinstance(value, bool)
    return isinstance(value, (int, float)) and not isinstance(value, bool)


# --------------------------------------------------------------------------- checks

def check_instance(inst: Instance):
    """Raise CatDBError unless every row is total, well-typed, and satisfies the path equations."""
    schema = inst.schema
    if inst.count() > MAX_ROWS:
        raise CatDBError(f"인스턴스 `{inst.name}`의 행이 {MAX_ROWS}개를 초과했습니다.", inst.line)
    for entity in schema.entities:
        for rid, row in inst.rows.get(entity, {}).items():
            line = inst.row_lines.get((entity, rid), inst.line)
            for fk in schema.outgoing(entity):
                target = schema.fks[fk][1]
                if row.get(fk) is None:
                    raise CatDBError(f"`{entity} {rid}`에 외래 키 `{fk} : {entity} → {target}` 값이 없습니다.", line)
                if row[fk] not in inst.rows.get(target, {}):
                    raise CatDBError(f"`{entity} {rid}`.{fk} = `{row[fk]}` 이(가) `{target}` 테이블에 없습니다.", line)
            for attr, (src, ty) in schema.attrs.items():
                if src == entity and not _value_ok(row.get(attr), ty):
                    raise CatDBError(f"`{entity} {rid}`.{attr} 값의 타입이 {ty}가 아닙니다.", line)
    for eq in schema.equations:
        for rid in inst.rows.get(eq.entity, {}):
            left = eval_path(inst, eq.entity, rid, eq.lhs)
            right = eval_path(inst, eq.entity, rid, eq.rhs)
            if left != right:
                line = inst.row_lines.get((eq.entity, rid), inst.line)
                raise CatDBError(
                    f"인스턴스 `{inst.name}`의 `{eq.entity} {rid}`가 경로 등식 `{eq.name}` ({eq.text})을 "
                    f"만족하지 않습니다: {left[1]!r} ≠ {right[1]!r}", line,
                )


def paths_equal(schema: Schema, entity, p, q, limit=400):
    """Semi-decide p = q in the finitely presented schema by bidirectional rewriting."""
    if p == q:
        return True
    rules = []
    for eq in schema.equations:
        rules.append((eq.lhs, eq.rhs))
        rules.append((eq.rhs, eq.lhs))
    seen = {tuple(p)}
    frontier = [list(p)]
    while frontier and len(seen) < limit:
        word = frontier.pop()
        for lhs, rhs in rules:
            n = len(lhs)
            if not n:
                continue  # inserting a loop needs the entity at each position; only deletion is safe untyped
            for i in range(len(word) - n + 1):
                if word[i:i + n] != lhs:
                    continue
                new = word[:i] + rhs + word[i + n:]
                if new == list(q):
                    return True
                key = tuple(new)
                if key not in seen and len(new) <= 2 * max(len(p), len(q)) + 4:
                    seen.add(key)
                    frontier.append(new)
    return False


# --------------------------------------------------------------------------- migrations

def delta(mapping: Mapping, inst: Instance, name, line):
    """Δ_F : T-Inst → S-Inst, precomposition with the schema functor F : S → T."""
    if inst.schema is not mapping.target:
        raise CatDBError(
            f"Δ_{mapping.name}에는 `{mapping.target.name}` 인스턴스가 필요하지만 `{inst.name} : {inst.schema.name}`가 주어졌습니다.", line)
    src = mapping.source
    rows = {}
    for entity in src.entities:
        image = mapping.entities[entity]
        table = {}
        for rid in inst.rows.get(image, {}):
            row = {}
            for fk in src.outgoing(entity):
                row[fk] = eval_path(inst, image, rid, mapping.fks[fk])[1]
            for attr, (a_src, _) in src.attrs.items():
                if a_src == entity:
                    row[attr] = eval_path(inst, image, rid, mapping.attrs[attr])[1]
            table[rid] = row
        rows[entity] = table
    return Instance(name, src, rows, line, origin=f"Δ_{mapping.name}({inst.name})")


class _UnionFind:
    def __init__(self):
        self.parent = []

    def add(self):
        self.parent.append(len(self.parent))
        return len(self.parent) - 1

    def find(self, x):
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return False
        if rb < ra:
            ra, rb = rb, ra
        self.parent[rb] = ra
        return True


def sigma(mapping: Mapping, inst: Instance, name, line):
    """Σ_F : S-Inst → T-Inst, the left adjoint of Δ_F, computed by a congruence-closure chase."""
    if inst.schema is not mapping.source:
        raise CatDBError(
            f"Σ_{mapping.name}에는 `{mapping.source.name}` 인스턴스가 필요하지만 `{inst.name} : {inst.schema.name}`가 주어졌습니다.", line)
    src, tgt = mapping.source, mapping.target
    uf = _UnionFind()
    entity_of, label = [], []
    base = {}
    fkval = {}

    def new(entity, lab):
        if len(entity_of) >= MAX_CHASE:
            raise CatDBError(
                f"Σ_{mapping.name} 체이스가 {MAX_CHASE}개 원소 안에서 수렴하지 않습니다. 대상 스키마에 순환 외래 키를 닫는 경로 등식이 필요합니다.", line)
        entity_of.append(entity)
        label.append(lab)
        return uf.add()

    def step(e, fk):
        r = uf.find(e)
        key = (fk, r)
        if key not in fkval:
            fkval[key] = new(tgt.fks[fk][1], ("skolem", fk, r))
        return uf.find(fkval[key])

    def walk(e, path):
        for fk in path:
            e = step(e, fk)
        return uf.find(e)

    for entity in src.entities:
        for rid in inst.rows.get(entity, {}):
            base[(entity, rid)] = new(mapping.entities[entity], ("row", entity, rid))
    for fk, (s_entity, s_target) in src.fks.items():
        for rid, row in inst.rows.get(s_entity, {}).items():
            uf.union(walk(base[(s_entity, rid)], mapping.fks[fk]), base[(s_target, row[fk])])

    fk_equations = [eq for eq in tgt.equations if all(s in tgt.fks for s in eq.lhs + eq.rhs)]
    while True:
        before = (len(entity_of), sum(1 for i in range(len(entity_of)) if uf.find(i) == i))
        changed = False
        for eq in fk_equations:
            for e in range(len(entity_of)):
                if uf.find(e) == e and entity_of[e] == eq.entity:
                    changed |= uf.union(walk(e, eq.lhs), walk(e, eq.rhs))
        for e in range(len(entity_of)):
            if uf.find(e) == e:
                for fk in tgt.outgoing(entity_of[e]):
                    step(e, fk)
        rebuilt = {}
        for (fk, r), v in fkval.items():
            key = (fk, uf.find(r))
            if key in rebuilt:
                changed |= uf.union(rebuilt[key], v)
            else:
                rebuilt[key] = v
        fkval = rebuilt
        after = (len(entity_of), sum(1 for i in range(len(entity_of)) if uf.find(i) == i))
        if not changed and before == after:
            break

    values = {}

    def assign(attr, e, value, where):
        key = (attr, uf.find(e))
        if value is None:
            return False
        if key in values and values[key] != value:
            raise CatDBError(
                f"Σ_{mapping.name} 결과에서 `{attr}` 값이 충돌합니다 ({values[key]!r} ≠ {value!r}, {where}).", line)
        if key in values:
            return False
        values[key] = value
        return True

    for attr, (s_entity, _) in src.attrs.items():
        image = mapping.attrs[attr]
        for rid, row in inst.rows.get(s_entity, {}).items():
            assign(image[-1], walk(base[(s_entity, rid)], image[:-1]), row.get(attr), f"{s_entity} {rid}")
    attr_equations = [eq for eq in tgt.equations if eq.lhs and eq.lhs[-1] in tgt.attrs]
    changed = True
    while changed:
        changed = False
        for eq in attr_equations:
            for e in range(len(entity_of)):
                if uf.find(e) != e or entity_of[e] != eq.entity:
                    continue
                a = walk(e, eq.lhs[:-1])
                b = walk(e, eq.rhs[:-1])
                va = values.get((eq.lhs[-1], a))
                vb = values.get((eq.rhs[-1], b))
                changed |= assign(eq.lhs[-1], a, vb, eq.name) | assign(eq.rhs[-1], b, va, eq.name)

    members = {}
    for e in range(len(entity_of)):
        members.setdefault(uf.find(e), []).append(e)
    names = {}
    taken = {}

    def element_name(r):
        if r in names:
            return names[r]
        rows_here = sorted(label[m] for m in members[r] if label[m][0] == "row")
        if rows_here:
            _, s_entity, rid = rows_here[0]
            candidate = rid
            if candidate in taken.setdefault(entity_of[r], set()):
                candidate = f"{s_entity}.{rid}"
        else:
            _, fk, parent = label[min(members[r])]
            candidate = f"{fk}({element_name(uf.find(parent))})"
        bucket = taken.setdefault(entity_of[r], set())
        unique, n = candidate, 2
        while unique in bucket:
            unique, n = f"{candidate}#{n}", n + 1
        bucket.add(unique)
        names[r] = unique
        return unique

    reps = sorted(members, key=lambda r: (min(label[m] for m in members[r])[0] != "row", r))
    rows = {entity: {} for entity in tgt.entities}
    for r in reps:
        entity = entity_of[r]
        row = {fk: element_name(uf.find(fkval[(fk, r)])) for fk in tgt.outgoing(entity)}
        for attr, (a_src, _) in tgt.attrs.items():
            if a_src == entity:
                row[attr] = values.get((attr, r))
        rows[entity][element_name(r)] = row
    return Instance(name, tgt, rows, line, origin=f"Σ_{mapping.name}({inst.name})")


# --------------------------------------------------------------------------- statements

class DatabaseState:
    """Everything the database statements of one `.cat` source declare, plus the store plan."""

    def __init__(self, env, store=None):
        self.env = env
        self.store = store
        self.databases = []
        self.schemas = {}
        self.mappings = {}
        self.instances = {}
        self.plan = []

    @property
    def used(self):
        return bool(self.databases or self.schemas or self.mappings or self.instances or self.plan)

    def handle(self, line, header, body):
        word = header.split(None, 1)[0]
        handler = {
            "schema": self._schema, "instance": self._instance, "mapping": self._mapping,
            "database": self._database, "drop": self._drop,
        }[word]
        return handler(line, header, body)

    # -- database / drop -------------------------------------------------------

    def _database(self, line, header, body):
        if body:
            raise CatDBError("`database` 선언에는 본문이 없습니다.", body[0][0])
        names = [n for n in re.split(r"[\s,]+", header[len("database"):].strip()) if n]
        if not names:
            raise CatDBError("`database <이름>` 형식으로 저장할 데이터베이스를 지정하세요.", line)
        for n in names:
            if not DB_NAME_RE.match(n):
                raise CatDBError(f"데이터베이스 이름 `{n}`은 영문 소문자로 시작하는 24자 이하의 소문자·숫자·`_`여야 합니다.", line)
            if n not in self.databases:
                self.databases.append(n)
        return {"tactic": "database", "hint": f"범주형 데이터베이스 저장소 {', '.join(names)} 지정", "highlightEdges": []}

    def _require_database(self, name, line):
        if name not in self.databases:
            raise CatDBError(f"`database {name}`으로 먼저 저장할 데이터베이스를 지정하세요.", line)

    def _drop(self, line, header, body):
        m = re.match(rf"^drop\s+(?:instance\s+)?({IDENT})\s+from\s+({IDENT})$", header)
        if not m or body:
            raise CatDBError("`drop <인스턴스> from <데이터베이스>` 형식으로 쓰세요.", line)
        inst, db = m.group(1), m.group(2)
        self._require_database(db, line)
        self.plan.append({"op": "drop", "database": db, "instance": inst})
        return {"tactic": "drop", "hint": f"데이터베이스 `{db}`에서 인스턴스 `{inst}`의 테이블 삭제", "highlightEdges": []}

    # -- schema ------------------------------------------------------------------

    def _schema(self, line, header, body):
        m = re.match(rf"^schema\s+({IDENT})\s*(?:where|:)?$", header)
        if not m:
            raise CatDBError("`schema <이름>` 다음 줄부터 들여써서 entity · fk · attr · eq 를 선언하세요.", line)
        name = m.group(1)
        if name in self.schemas or name in self.env["categories"]:
            raise CatDBError(f"범주 또는 스키마 `{name}`이(가) 이미 선언되었습니다.", line)
        schema = Schema(name, line)
        senv = schema.env
        senv["categories"].append(name)
        for ty in TYPES:
            senv["objects"][ty] = {"category": name}
        used_names = set()

        def fresh(n, ln):
            if not _IDENT_RE.match(n):
                raise CatDBError(f"`{n}`은(는) 올바른 이름이 아닙니다.", ln)
            if n in used_names or n in TYPES or n in RESERVED_COLUMNS or n in ("id", "inv"):
                raise CatDBError(f"스키마 `{name}`에서 이름 `{n}`을(를) 다시 쓸 수 없습니다.", ln)
            used_names.add(n)
            return n

        def signature(rest, ln, what):
            m2 = re.match(rf"^({IDENT}(?:\s*,\s*{IDENT})*)\s*:\s*({IDENT})\s*(?:->|→)\s*({IDENT})$", rest)
            if not m2:
                raise CatDBError(f"`{what} 이름 : 출발 -> 도착` 형식으로 쓰세요.", ln)
            return [x.strip() for x in m2.group(1).split(",")], m2.group(2), m2.group(3)

        for ln, text in body:
            kw, _, rest = text.partition(" ")
            rest = rest.strip()
            if kw in ("entity", "entities"):
                for n in [x for x in re.split(r"[\s,]+", rest) if x]:
                    schema.entities.append(fresh(n, ln))
                    senv["objects"][n] = {"category": name}
            elif kw in ("fk", "foreign_key"):
                names, src, dst = signature(rest, ln, "fk")
                for ent in (src, dst):
                    if ent not in schema.entities:
                        raise CatDBError(f"외래 키의 양끝은 스키마 `{name}`의 entity여야 합니다 (`{ent}`).", ln)
                for n in names:
                    schema.fks[fresh(n, ln)] = (src, dst)
                    senv["morphisms"][n] = {"dom": cat.ObjName(src), "cod": cat.ObjName(dst), "category": name, "kind": "morphism"}
            elif kw in ("attr", "attribute"):
                names, src, ty = signature(rest, ln, "attr")
                if src not in schema.entities:
                    raise CatDBError(f"속성의 출발은 스키마 `{name}`의 entity여야 합니다 (`{src}`).", ln)
                if ty not in TYPES:
                    raise CatDBError(f"속성 타입은 {', '.join(TYPES)} 중 하나입니다 (`{ty}`).", ln)
                for n in names:
                    schema.attrs[fresh(n, ln)] = (src, ty)
                    senv["morphisms"][n] = {"dom": cat.ObjName(src), "cod": cat.ObjName(ty), "category": name, "kind": "morphism"}
            elif kw in ("eq", "path_eq", "equation"):
                m2 = re.match(rf"^({IDENT})\s*:\s*(.+)$", rest)
                eq_name, eq_text = (m2.group(1), m2.group(2)) if m2 else (f"eq{len(schema.equations) + 1}", rest)
                if "=" not in eq_text:
                    raise CatDBError("`eq 이름 : 경로 = 경로` 형식으로 쓰세요.", ln)
                left, right = eq_text.split("=", 1)
                lp, ld, lc = parse_path(left, schema, ln)
                rp, rd, rc = parse_path(right, schema, ln)
                if (ld, lc) != (rd, rc):
                    raise CatDBError(f"경로 등식 `{eq_name}` 양변의 타입이 다릅니다: {ld} → {lc} ≠ {rd} → {rc}", ln)
                if ld in TYPES:
                    raise CatDBError(f"경로 등식 `{eq_name}`은 entity에서 시작해야 합니다.", ln)
                if any(e.name == eq_name for e in schema.equations):
                    raise CatDBError(f"경로 등식 이름 `{eq_name}`이 중복되었습니다.", ln)
                schema.equations.append(Equation(eq_name, ld, lp, rp, eq_text.strip()))
            else:
                raise CatDBError(f"스키마 본문에는 entity · fk · attr · eq 만 쓸 수 있습니다 (`{kw}`).", ln)
        if not schema.entities:
            raise CatDBError(f"스키마 `{name}`에 entity가 없습니다.", line)
        self.schemas[name] = schema
        self._register_category(schema)
        counts = f"entity {len(schema.entities)} · fk {len(schema.fks)} · attr {len(schema.attrs)} · eq {len(schema.equations)}"
        return {
            "tactic": "schema", "hint": f"스키마 범주 `{name}` 선언 ({counts})", "highlightEdges": list(schema.fks),
            "dbDiagram": {
                "kind": "schema",
                "title": f"스키마 범주 {name}",
                "subtitle": "대상 = entity (테이블) · 사상 = 외래 키 · 대상 아래 = 속성 a : E → 타입",
                "frames": [quiver(schema)],
                "equations": equation_cells(schema),
            },
        }

    def _register_category(self, schema: Schema):
        """Expose entities, foreign keys, and entity-only path equations to the `.cat` prover."""
        env = self.env
        env["categories"].append(schema.name)
        for ent in schema.entities:
            env["objects"].setdefault(ent, {"category": schema.name})
        own = set()
        for fk, (src, dst) in schema.fks.items():
            if fk not in env["morphisms"] and env["objects"][src]["category"] == schema.name and env["objects"][dst]["category"] == schema.name:
                env["morphisms"][fk] = {"dom": cat.ObjName(src), "cod": cat.ObjName(dst), "category": schema.name, "kind": "morphism"}
                own.add(fk)
        for eq in schema.equations:
            if env["objects"][eq.entity]["category"] == schema.name and set(eq.lhs + eq.rhs) <= own:
                env["laws"][f"{schema.name}.{eq.name}"] = (_path_term(eq.lhs, eq.entity), _path_term(eq.rhs, eq.entity))

    # -- mapping -----------------------------------------------------------------

    def _schema_named(self, name, line):
        if name not in self.schemas:
            raise CatDBError(f"선언되지 않은 스키마: `{name}`", line)
        return self.schemas[name]

    def _mapping(self, line, header, body):
        m = re.match(rf"^mapping\s+({IDENT})\s*:\s*({IDENT})\s*(?:->|→)\s*({IDENT})\s*(?:where)?$", header)
        if not m:
            raise CatDBError("`mapping F : S -> T` 형식으로 선언하세요.", line)
        name = m.group(1)
        if name in self.mappings or name in self.env["functors"]:
            raise CatDBError(f"함자 또는 매핑 `{name}`이(가) 이미 선언되었습니다.", line)
        src, tgt = self._schema_named(m.group(2), line), self._schema_named(m.group(3), line)
        mp = Mapping(name, line, src, tgt)
        lines_of = {}
        for ln, text in body:
            m2 = re.match(rf"^(entity|fk|attr)\s+({IDENT})\s*(?:->|→|↦|=)\s*(.+)$", text)
            if not m2:
                raise CatDBError("매핑 본문은 `entity A -> X`, `fk f -> 경로`, `attr a -> 경로` 형식입니다.", ln)
            kind, key, value = m2.groups()
            lines_of[(kind, key)] = ln
            if kind == "entity":
                if key not in src.entities:
                    raise CatDBError(f"`{key}`는 스키마 `{src.name}`의 entity가 아닙니다.", ln)
                if value.strip() not in tgt.entities:
                    raise CatDBError(f"`{value.strip()}`는 스키마 `{tgt.name}`의 entity가 아닙니다.", ln)
                mp.entities[key] = value.strip()
            else:
                table = src.fks if kind == "fk" else src.attrs
                if key not in table:
                    raise CatDBError(f"`{key}`는 스키마 `{src.name}`의 {kind}가 아닙니다.", ln)
                getattr(mp, kind + "s")[key] = value.strip()
        for ent in src.entities:
            if ent not in mp.entities:
                if ent not in tgt.entities:
                    raise CatDBError(f"매핑 `{name}`에 `entity {ent} -> ...`가 필요합니다.", line)
                mp.entities[ent] = ent
        for kind, table in (("fk", src.fks), ("attr", src.attrs)):
            target = mp.fks if kind == "fk" else mp.attrs
            for key, (s_src, s_dst) in table.items():
                ln = lines_of.get((kind, key), line)
                text = target.get(key)
                if text is None:
                    same = tgt.fks.get(key) if kind == "fk" else tgt.attrs.get(key)
                    expected = (mp.entities[s_src], mp.entities[s_dst] if kind == "fk" else s_dst)
                    if same != expected:
                        raise CatDBError(f"매핑 `{name}`에 `{kind} {key} -> ...`가 필요합니다.", line)
                    text = key
                path, dom, cod = parse_path(text, tgt, ln)
                want_cod = mp.entities[s_dst] if kind == "fk" else s_dst
                if dom != mp.entities[s_src] or cod != want_cod:
                    raise CatDBError(
                        f"`{kind} {key}`의 상 `{text}`의 타입은 {mp.entities[s_src]} → {want_cod} 이어야 하지만 {dom} → {cod} 입니다.", ln)
                if kind == "attr" and (not path or path[-1] not in tgt.attrs):
                    raise CatDBError(f"`attr {key}`는 대상 스키마의 속성으로 끝나는 경로로 보내야 합니다.", ln)
                target[key] = path
        for eq in src.equations:
            if not paths_equal(tgt, mp.entities[eq.entity], mp.image(eq.lhs), mp.image(eq.rhs)):
                mp.warnings.append(f"`{eq.name}`의 상이 `{tgt.name}`의 등식에서 유도되는지 확인하지 못했습니다. Δ 결과의 행 수준 검사로 확인합니다.")
        self.mappings[name] = mp
        if name not in self.env["functors"]:
            self.env["functors"][name] = {"src": src.name, "dst": tgt.name}
        hint = f"스키마 함자 `{name} : {src.name} → {tgt.name}` (Δ/Σ 데이터 이전)"
        if mp.warnings:
            hint += " · 주의: " + " ".join(mp.warnings)
        return {"tactic": "mapping", "hint": hint, "highlightEdges": [name], "dbDiagram": mapping_diagram(mp)}

    # -- instance ----------------------------------------------------------------

    def _instance(self, line, header, body):
        m = re.match(rf"^instance\s+({IDENT})\s*:\s*({IDENT})(.*)$", header)
        if not m:
            raise CatDBError("`instance I : 스키마 [in 데이터베이스]` 형식으로 선언하세요.", line)
        name, schema_name, rest = m.group(1), m.group(2), m.group(3).strip()
        if name in self.instances:
            raise CatDBError(f"인스턴스 `{name}`이(가) 이미 선언되었습니다.", line)
        schema = self._schema_named(schema_name, line)
        target = None
        tm = re.search(rf"(?:^|\s)in\s+({IDENT})$", rest)
        if tm:
            target = tm.group(1)
            rest = rest[:tm.start()].strip()
            self._require_database(target, line)
        if rest in ("", "where"):
            inst = self._literal_instance(name, schema, line, body)
        elif rest.startswith(":="):
            if body:
                raise CatDBError("Δ/Σ로 계산한 인스턴스에는 본문을 쓸 수 없습니다.", body[0][0])
            mm = re.match(rf"^:=\s*(delta|sigma|Δ|Σ)\s+({IDENT})\s+({IDENT})$", rest)
            if not mm:
                raise CatDBError("`instance J : S := delta F I` 또는 `:= sigma F I` 형식으로 쓰세요.", line)
            op, fname, iname = mm.groups()
            if fname not in self.mappings:
                raise CatDBError(f"선언되지 않은 매핑: `{fname}`", line)
            if iname not in self.instances:
                raise CatDBError(f"선언되지 않은 인스턴스: `{iname}`", line)
            mp, source = self.mappings[fname], self.instances[iname]
            inst = (delta if op in ("delta", "Δ") else sigma)(mp, source, name, line)
            if inst.schema is not schema:
                raise CatDBError(f"`{op} {fname} {iname}`의 결과는 `{inst.schema.name}` 인스턴스입니다 (`{schema_name}` 아님).", line)
        elif rest.startswith("from "):
            if body:
                raise CatDBError("`from`으로 불러오는 인스턴스에는 본문을 쓸 수 없습니다.", body[0][0])
            mm = re.match(rf"^from\s+({IDENT})(?:\.({IDENT}))?$", rest)
            if not mm:
                raise CatDBError("`instance I : S from 데이터베이스[.저장된인스턴스]` 형식으로 쓰세요.", line)
            source_db, stored = mm.group(1), mm.group(2) or name
            self._require_database(source_db, line)
            inst = self._load(name, schema, source_db, stored, line)
        else:
            raise CatDBError(f"인스턴스 선언을 해석할 수 없습니다: `{rest}`", line)
        check_instance(inst)
        inst.database = target
        self.instances[name] = inst
        if target:
            self.plan.append({
                "op": "store", "database": target, "instance": name,
                "schema": schema.to_json(), "rows": inst.rows, "origin": inst.origin,
            })
        where = f" → 데이터베이스 `{target}`에 저장" if target else ""
        return {
            "tactic": "instance",
            "hint": f"인스턴스 `{name} : {schema.name} → Set` ({inst.origin}, 행 {inst.count()}개){where}",
            "highlightEdges": [],
            "dbDiagram": instance_diagram(inst),
        }

    def _literal_instance(self, name, schema, line, body):
        rows = {ent: {} for ent in schema.entities}
        inst = Instance(name, schema, rows, line)
        for ln, text in body:
            m = _ROW_RE.match(text)
            if not m:
                raise CatDBError("행은 `Entity 행ID { 열 = 값, ... }` 형식으로 씁니다.", ln)
            entity, rid, fields = m.group(1), _unquote(m.group(2), ln), m.group(3).strip()
            if entity not in schema.entities:
                raise CatDBError(f"`{entity}`는 스키마 `{schema.name}`의 entity가 아닙니다.", ln)
            if rid in rows[entity]:
                raise CatDBError(f"`{entity}` 테이블에 행 `{rid}`가 이미 있습니다.", ln)
            if fields.startswith("{"):
                if not fields.endswith("}"):
                    raise CatDBError("`{`로 시작한 열 목록은 `}`로 닫아야 합니다.", ln)
                fields = fields[1:-1].strip()
            row = {}
            pos = 0
            while pos < len(fields):
                fm = _FIELD_RE.match(fields, pos)
                if not fm or fm.end() == pos:
                    raise CatDBError(f"열 값을 해석할 수 없습니다: `{fields[pos:pos + 24]}`", ln)
                col, token = fm.group(1), fm.group(2)
                if col in row:
                    raise CatDBError(f"열 `{col}`을(를) 두 번 지정했습니다.", ln)
                if col in schema.fks and schema.fks[col][0] == entity:
                    if token == "null":
                        raise CatDBError(f"외래 키 `{col}`에는 null을 넣을 수 없습니다.", ln)
                    row[col] = _unquote(token, ln)
                elif col in schema.attrs and schema.attrs[col][0] == entity:
                    row[col] = coerce(token, schema.attrs[col][1], col, ln)
                else:
                    raise CatDBError(f"`{entity}` 테이블에 열 `{col}`이(가) 없습니다.", ln)
                pos = fm.end()
            for attr, (src, _) in schema.attrs.items():
                if src == entity:
                    row.setdefault(attr, None)
            rows[entity][rid] = row
            inst.row_lines[(entity, rid)] = ln
        return inst

    def _load(self, name, schema, database, stored, line):
        if self.store is None:
            raise CatDBError("범주형 데이터베이스 저장소(QNB_CATDB_DSN)가 설정되지 않아 인스턴스를 불러올 수 없습니다.", line)
        try:
            record = self.store.load(database, stored)
        except Exception as exc:  # the store reports its own failures as text
            raise CatDBError(f"데이터베이스 `{database}`에서 `{stored}`를 불러오지 못했습니다: {exc}", line) from exc
        if record is None:
            raise CatDBError(f"데이터베이스 `{database}`에 저장된 인스턴스 `{stored}`가 없습니다.", line)
        stored_sig = {k: record["schema"][k] for k in ("entities", "fks", "attrs")}
        if stored_sig != schema.signature():
            raise CatDBError(f"저장된 `{stored}`의 스키마 `{record['schema'].get('name')}`가 `{schema.name}`과 다릅니다.", line)
        rows = {ent: dict(record["rows"].get(ent, {})) for ent in schema.entities}
        return Instance(name, schema, rows, line, origin=f"{database}.{stored}")

    # -- visualization -----------------------------------------------------------

    def to_json(self):
        instances = []
        for inst in self.instances.values():
            tables = []
            for ent in inst.schema.entities:
                cols = inst.schema.columns(ent)
                table = inst.rows.get(ent, {})
                preview = [[rid] + [row.get(c["name"]) for c in cols] for rid, row in list(table.items())[:MAX_PREVIEW_ROWS]]
                tables.append({"entity": ent, "columns": cols, "rows": preview, "total": len(table)})
            instances.append({
                "name": inst.name, "schema": inst.schema.name, "origin": inst.origin,
                "database": inst.database, "line": inst.line, "tables": tables,
            })
        return {
            "databases": list(self.databases),
            "schemas": [s.to_json() for s in self.schemas.values()],
            "mappings": [m.to_json() for m in self.mappings.values()],
            "instances": instances,
            "plan": [{k: v for k, v in op.items() if k in ("op", "database", "instance")} for op in self.plan],
        }


# --------------------------------------------------------------------------- diagrams
#
# Specs for the category pane: a schema is drawn as its category (entities and types as objects,
# foreign keys and attributes as arrows) with each path equation as a commuting cell, a mapping as
# a functor between two schema frames, and an instance as a functor into Set whose objects are the
# sets of rows.

def quiver(schema: Schema, inst: Instance | None = None, *, preview=4):
    nodes = []
    for ent in schema.entities:
        node = {"id": ent, "math": cat.math_name(ent), "kind": "entity"}
        if inst is not None:
            ids = list(inst.rows.get(ent, {}))
            shown = ", ".join(i if len(i) <= 12 else i[:11] + "…" for i in ids[:preview])
            if len(shown) > 30:
                shown = shown[:29] + "…"
            elif len(ids) > preview:
                shown += ", …"
            node["sub"] = f"{{{shown}}}  |{len(ids)}|" if ids else "∅"
        nodes.append(node)
    for ty in dict.fromkeys(ty for _, ty in schema.attrs.values()):
        nodes.append({"id": ty, "math": ty, "kind": "type"})
    edges = [
        {"id": f, "math": cat.math_name(f), "source": src, "target": dst, "kind": "fk"}
        for f, (src, dst) in schema.fks.items()
    ] + [
        {"id": a, "math": cat.math_name(a), "source": src, "target": ty, "kind": "attr"}
        for a, (src, ty) in schema.attrs.items()
    ]
    name = f"{cat.math_name(inst.name)} : {schema.name} → Set" if inst is not None else schema.name
    return {"name": name, "nodes": nodes, "edges": edges}


def equation_cells(schema: Schema):
    cells = []
    for eq in schema.equations:
        diagram = cat.path_diagram(_path_term(eq.lhs, eq.entity), _path_term(eq.rhs, eq.entity), schema.env, commutes=True)
        if diagram:
            cells.append({"name": eq.name, "text": eq.text, "diagram": diagram})
    return cells


def mapping_diagram(mp: Mapping):
    images = []
    for f in mp.source.fks:
        images.append({"name": cat.math_name(f), "image": _path_math(mp.fks[f], mp.entities[mp.source.fks[f][0]]), "kind": "fk"})
    for a in mp.source.attrs:
        images.append({"name": cat.math_name(a), "image": _path_math(mp.attrs[a], mp.entities[mp.source.attrs[a][0]]), "kind": "attr"})
    return {
        "kind": "mapping",
        "title": f"스키마 함자 {mp.name} : {mp.source.name} → {mp.target.name}",
        "subtitle": "점선 = 대상(entity)의 상 · 아래 = 외래 키와 속성이 가는 경로",
        "functor": cat.math_name(mp.name),
        "frames": [quiver(mp.source), quiver(mp.target)],
        "objectMap": [[s_ent, t_ent] for s_ent, t_ent in mp.entities.items()],
        "arrowMap": images,
    }


def instance_diagram(inst: Instance):
    origin = inst.origin if inst.origin != "literal" else "행 목록"
    return {
        "kind": "instance",
        "title": f"함자 {inst.name} : {inst.schema.name} → Set  ({origin})",
        "subtitle": f"대상 E 아래 = 집합 {inst.name}(E)의 행 (|·| = 행 수) · 화살표 f = 행을 행으로 보내는 함수 {inst.name}(f)",
        "frames": [quiver(inst.schema, inst)],
        "equations": [dict(cell, holds=True) for cell in equation_cells(inst.schema)],
    }


def _path_math(path, entity):
    return cat.math_morph(_path_term(path, entity))


def _path_term(path, entity):
    term = cat.MorphId(cat.ObjName(entity))
    for step in path:
        term = cat.MorphVar(step) if isinstance(term, cat.MorphId) else cat.MorphComp(cat.MorphVar(step), term)
    return term
