"""The dedicated PostgreSQL behind orchestration ``database`` nodes.

It is its own server (Compose service ``orchdb``), separate from the proof journal and from the
categorical databases. Every orchestration of a workspace gets its own schema
(``o<owner>_<orchestration>``), owned by that workspace's login role ``qnb_orch_w<owner>``.
SQL written by the CLI agent runs on a connection *as that role* — never as the administrator — so it
can create and change tables in its workspace's schemas and cannot reach other workspaces or the server.
"""
from __future__ import annotations

import os
import re
import threading

from .runtime import RequestError

MAX_ROWS = 500
STATEMENT_TIMEOUT_MS = 10000
_ready = set()
_lock = threading.Lock()


def admin_dsn():
    return os.environ.get("QNB_ORCHDB_DSN", "").strip()


def configured():
    return bool(admin_dsn())


def role_for(owner_id):
    return f"qnb_orch_w{int(owner_id)}"


def schema_for(owner_id, orchestration):
    name = re.sub(r"[^a-z0-9_]", "_", orchestration.lower())
    return f"o{int(owner_id)}_{name}"[:63]


def _connect(**kwargs):
    import psycopg
    from psycopg.conninfo import make_conninfo

    if not configured():
        raise RequestError("오케스트레이션 전용 DB(QNB_ORCHDB_DSN)가 설정되지 않았습니다.", 503)
    try:
        return psycopg.connect(make_conninfo(admin_dsn(), **kwargs), connect_timeout=5, autocommit=False,
                               options=f"-c statement_timeout={STATEMENT_TIMEOUT_MS}")
    except psycopg.Error as exc:
        raise RequestError(f"오케스트레이션 전용 DB에 연결하지 못했습니다: {exc}", 503) from exc


def ensure(owner_id, orchestration):
    """Create the workspace role and the orchestration's schema once; returns the schema name."""
    from psycopg import sql

    role, schema = role_for(owner_id), schema_for(owner_id, orchestration)
    with _lock:
        if (role, schema) in _ready:
            return schema
        with _connect() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
                if cur.fetchone() is None:
                    cur.execute(sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT "
                                        "CONNECTION LIMIT 8").format(sql.Identifier(role)))
                cur.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
                cur.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {} AUTHORIZATION {}").format(
                    sql.Identifier(schema), sql.Identifier(role)))
            conn.commit()
        _ready.add((role, schema))
    return schema


def execute(owner_id, orchestration, statements):
    """Run SQL as the workspace role inside the orchestration's schema, in one transaction.

    Returns the last statement's rows (at most ``MAX_ROWS``) and per-statement row counts."""
    import psycopg

    if isinstance(statements, str):
        statements = [statements]
    if not statements or not all(isinstance(s, str) and s.strip() for s in statements):
        raise RequestError("실행할 SQL 문장이 필요합니다.")
    schema = ensure(owner_id, orchestration)
    results = []
    try:
        with _connect(user=role_for(owner_id)) as conn:
            with conn.cursor() as cur:
                cur.execute(f'SET search_path TO "{schema}"')
                for text in statements:
                    cur.execute(text)
                    entry = {"sql": text.strip()[:200], "rowcount": cur.rowcount}
                    if cur.description is not None:
                        rows = cur.fetchmany(MAX_ROWS + 1)
                        entry["columns"] = [d.name for d in cur.description]
                        entry["rows"] = [list(r) for r in rows[:MAX_ROWS]]
                        entry["truncated"] = len(rows) > MAX_ROWS
                    results.append(entry)
            conn.commit()
    except psycopg.Error as exc:
        raise RequestError(f"SQL 실행 실패 (전체 취소됨): {str(exc).strip()}", 422) from exc
    import json
    results = json.loads(json.dumps(results, default=str))
    last = results[-1]
    out = {"schema": schema, "statements": results}
    if "rows" in last:
        out["rows"] = [dict(zip(last["columns"], r)) for r in last["rows"]]
    return out


def describe(owner_id, orchestration):
    """Tables and columns of the orchestration's schema (for the agent's instruction)."""
    if not configured():
        return {"configured": False}
    schema = ensure(owner_id, orchestration)
    with _connect(user=role_for(owner_id)) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT table_name, column_name, data_type FROM information_schema.columns "
                        "WHERE table_schema = %s ORDER BY table_name, ordinal_position", (schema,))
            tables = {}
            for table, column, kind in cur.fetchall():
                tables.setdefault(table, []).append(f"{column} {kind}")
    return {"configured": True, "schema": schema, "tables": tables}
