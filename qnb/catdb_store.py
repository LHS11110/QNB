"""Materialize categorical database instances in the designated PostgreSQL database.

With ``QNB_PERSISTENCE=mysql`` the store is MySQL instead (qnb/catdb_mysql.py, same interface);
:func:`Session` and :func:`session_for` pick the implementation.

The store is a PostgreSQL server reserved for categorical databases (``QNB_CATDB_DSN``), separate
from the SQLite account store and the proof-journal PostgreSQL. Each account and declared
``database <name>`` owns one PostgreSQL schema ``qnb_<account>_<name>``. An instance ``I`` of a
categorical schema becomes one table ``"I.<Entity>"`` per entity:

* ``id text PRIMARY KEY`` holds the row identity,
* every foreign key is a ``NOT NULL`` column referencing the target entity's table (deferred, so
  cyclic schemas load in one transaction),
* every attribute is a typed nullable column,
* the view ``"I$violations"`` lists rows that break a path equation, so the database itself can
  recheck the commutativity constraints after outside edits.

The catalog table ``_qnb_instances`` records each instance's schema so it can be loaded back with
``instance J : S from <database>``.
"""
from __future__ import annotations

import os

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from .catdb import DB_NAME_RE, TYPES

SQL_TYPES = {"String": "text", "Int": "bigint", "Float": "double precision", "Bool": "boolean"}
CATALOG = "_qnb_instances"
MIGRATIONS = "_qnb_migrations"
LOCK_CLASS = 48105002
MAX_IDENTIFIER = 63
assert set(SQL_TYPES) == set(TYPES)


class StoreError(Exception):
    pass


def mysql():
    from . import appdb
    return appdb.persistence() == "mysql"


def dsn():
    """The categorical databases live on the same relational backend as everything else."""
    from . import dbbackend
    backend = dbbackend.active()
    if backend is not None:
        return backend.catdb_dsn
    return os.environ.get("QNB_CATDB_URL" if mysql() else "QNB_CATDB_DSN", "").strip()


def configured():
    return bool(dsn())


def connect(target=None):
    try:
        return psycopg.connect(target or dsn(), connect_timeout=5, options="-c statement_timeout=15000")
    except psycopg.Error as exc:
        raise StoreError(f"범주형 데이터베이스에 연결하지 못했습니다: {exc}") from exc


def namespace(owner, database):
    if not isinstance(database, str) or not DB_NAME_RE.match(database):
        raise StoreError("데이터베이스 이름은 영문 소문자로 시작하는 24자 이하의 소문자·숫자·`_`여야 합니다.")
    return f"qnb_{int(owner)}_{database}"


def table_name(instance, entity):
    name = f"{instance}.{entity}"
    if len(name.encode()) > MAX_IDENTIFIER:
        raise StoreError(f"테이블 이름 `{name}`이 PostgreSQL 식별자 한도({MAX_IDENTIFIER}바이트)를 넘습니다.")
    return name


def violations_view(instance):
    name = f"{instance}$violations"
    if len(name.encode()) > MAX_IDENTIFIER:
        raise StoreError(f"인스턴스 이름 `{instance}`이 너무 깁니다.")
    return name


def _path_sql(ns, instance, definition, entity, path, aliases):
    """Return (joins, expression) evaluating a schema path from alias t0 of ``entity``."""
    joins = []
    current_alias, current_entity = "t0", entity
    for step in path:
        if step in definition["fks"]:
            target = definition["fks"][step][1]
            alias = f"t{len(aliases)}"
            aliases.append(alias)
            joins.append(sql.SQL("LEFT JOIN {} {} ON {}.id = {}.{}").format(
                sql.Identifier(ns, table_name(instance, target)), sql.Identifier(alias),
                sql.Identifier(alias), sql.Identifier(current_alias), sql.Identifier(step),
            ))
            current_alias, current_entity = alias, target
        else:
            return joins, sql.SQL("{}.{}").format(sql.Identifier(current_alias), sql.Identifier(step))
    return joins, sql.SQL("{}.id").format(sql.Identifier(current_alias))


def _violations_sql(ns, instance, definition):
    parts = []
    for eq in definition["equations"]:
        aliases = ["t0"]
        lj, lexpr = _path_sql(ns, instance, definition, eq["entity"], eq["lhs"], aliases)
        rj, rexpr = _path_sql(ns, instance, definition, eq["entity"], eq["rhs"], aliases)
        parts.append(sql.SQL(
            "SELECT {eq}::text AS equation, {ent}::text AS entity, t0.id AS row_id, "
            "({l})::text AS lhs, ({r})::text AS rhs FROM {table} t0 {joins} WHERE ({l}) IS DISTINCT FROM ({r})"
        ).format(
            eq=sql.Literal(eq["name"]), ent=sql.Literal(eq["entity"]), l=lexpr, r=rexpr,
            table=sql.Identifier(ns, table_name(instance, eq["entity"])),
            joins=sql.SQL(" ").join(lj + rj),
        ))
    if not parts:
        return sql.SQL("SELECT NULL::text AS equation, NULL::text AS entity, NULL::text AS row_id, "
                       "NULL::text AS lhs, NULL::text AS rhs WHERE false")
    return sql.SQL(" UNION ALL ").join(parts)


class PostgresSession:
    """The store as seen by one account; passed to :func:`qnb.category.verify_and_visualize`."""

    def __init__(self, owner, url=None):
        self.owner = int(owner)
        self._url = url

    # -- helpers ----------------------------------------------------------------

    def _ensure(self, cursor, ns):
        cursor.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(ns)))
        cursor.execute(sql.SQL("""
            CREATE TABLE IF NOT EXISTS {} (
                instance TEXT PRIMARY KEY,
                schema_name TEXT NOT NULL,
                definition JSONB NOT NULL,
                origin TEXT NOT NULL,
                row_counts JSONB NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
        """).format(sql.Identifier(ns, CATALOG)))
        cursor.execute(sql.SQL("""
            CREATE TABLE IF NOT EXISTS {} (
                id BIGSERIAL PRIMARY KEY,
                source_db TEXT NOT NULL,
                source_instance TEXT NOT NULL,
                source_schema TEXT NOT NULL,
                target_instance TEXT NOT NULL,
                target_schema TEXT NOT NULL,
                operator TEXT NOT NULL,
                mapping_def JSONB NOT NULL,
                summary JSONB NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
        """).format(sql.Identifier(ns, MIGRATIONS)))

    def _exists(self, cursor, ns):
        cursor.execute("SELECT to_regclass(%s)", (f'"{ns}"."{CATALOG}"',))
        return cursor.fetchone()[0] is not None

    def _migrations_exists(self, cursor, ns):
        cursor.execute("SELECT to_regclass(%s)", (f'"{ns}"."{MIGRATIONS}"',))
        return cursor.fetchone()[0] is not None

    def _lock(self, cursor):
        cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", (LOCK_CLASS, self.owner))

    def _drop(self, cursor, ns, instance):
        cursor.execute(sql.SQL("SELECT definition FROM {} WHERE instance = %s").format(sql.Identifier(ns, CATALOG)), (instance,))
        row = cursor.fetchone()
        if row is None:
            return False
        cursor.execute(sql.SQL("DROP VIEW IF EXISTS {}").format(sql.Identifier(ns, violations_view(instance))))
        for entity in row[0]["entities"]:
            cursor.execute(sql.SQL("DROP TABLE IF EXISTS {} CASCADE").format(sql.Identifier(ns, table_name(instance, entity))))
        cursor.execute(sql.SQL("DELETE FROM {} WHERE instance = %s").format(sql.Identifier(ns, CATALOG)), (instance,))
        return True

    def _store(self, cursor, ns, op):
        instance, definition, rows = op["instance"], op["schema"], op["rows"]
        self._drop(cursor, ns, instance)
        names = {entity: table_name(instance, entity) for entity in definition["entities"]}
        for entity in definition["entities"]:
            columns = [sql.SQL("id TEXT PRIMARY KEY")]
            for fk, (src, _) in definition["fks"].items():
                if src == entity:
                    columns.append(sql.SQL("{} TEXT NOT NULL").format(sql.Identifier(fk)))
            for attr, (src, ty) in definition["attrs"].items():
                if src == entity:
                    columns.append(sql.SQL("{} {}").format(sql.Identifier(attr), sql.SQL(SQL_TYPES[ty])))
            cursor.execute(sql.SQL("CREATE TABLE {} ({})").format(
                sql.Identifier(ns, names[entity]), sql.SQL(", ").join(columns)))
            cursor.execute(sql.SQL("COMMENT ON TABLE {} IS {}").format(
                sql.Identifier(ns, names[entity]),
                sql.Literal(f"QNB categorical instance {instance} : {definition['name']}, entity {entity}"),
            ))
        for fk, (src, dst) in definition["fks"].items():
            cursor.execute(sql.SQL(
                "ALTER TABLE {} ADD FOREIGN KEY ({}) REFERENCES {} (id) DEFERRABLE INITIALLY DEFERRED"
            ).format(sql.Identifier(ns, names[src]), sql.Identifier(fk), sql.Identifier(ns, names[dst])))
        counts = {}
        for entity in definition["entities"]:
            cols = [fk for fk, (src, _) in definition["fks"].items() if src == entity]
            cols += [a for a, (src, _) in definition["attrs"].items() if src == entity]
            table = rows.get(entity, {})
            counts[entity] = len(table)
            if not table:
                continue
            with cursor.copy(sql.SQL("COPY {} ({}) FROM STDIN").format(
                sql.Identifier(ns, names[entity]),
                sql.SQL(", ").join(sql.Identifier(c) for c in ["id", *cols]),
            )) as copy:
                for rid, row in table.items():
                    copy.write_row([rid, *(row.get(c) for c in cols)])
        cursor.execute(sql.SQL("CREATE VIEW {} AS {}").format(
            sql.Identifier(ns, violations_view(instance)), _violations_sql(ns, instance, definition)))
        cursor.execute(sql.SQL("""
            INSERT INTO {} (instance, schema_name, definition, origin, row_counts) VALUES (%s, %s, %s, %s, %s)
        """).format(sql.Identifier(ns, CATALOG)), (
            instance, definition["name"], Jsonb(definition), op.get("origin", "literal"), Jsonb(counts),
        ))
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute(sql.SQL("SELECT equation, entity, row_id FROM {} LIMIT 1").format(
            sql.Identifier(ns, violations_view(instance))))
        broken = cursor.fetchone()
        if broken:
            raise StoreError(f"저장한 `{instance}`의 `{broken[1]} {broken[2]}`가 경로 등식 `{broken[0]}`을 만족하지 않습니다.")
        cursor.execute("SET CONSTRAINTS ALL DEFERRED")
        return [names[e] for e in definition["entities"]]

    # -- interface used by the `.cat` checker ----------------------------------

    def apply(self, plan):
        """Apply store/drop operations in one transaction; nothing changes if any step fails."""
        report = []
        with connect(self._url) as connection:
            try:
                with connection.transaction(), connection.cursor() as cursor:
                    self._lock(cursor)
                    for op in plan:
                        ns = namespace(self.owner, op["database"])
                        self._ensure(cursor, ns)
                        if op["op"] == "store":
                            tables = self._store(cursor, ns, op)
                            mig = op.get("migration")
                            if mig:
                                cursor.execute(sql.SQL("""
                                    INSERT INTO {} (
                                        source_db, source_instance, source_schema,
                                        target_instance, target_schema, operator,
                                        mapping_def, summary
                                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                                """).format(sql.Identifier(ns, MIGRATIONS)), (
                                    mig.get("sourceDatabase", ""),
                                    mig.get("sourceInstance", ""),
                                    mig.get("sourceSchema", ""),
                                    mig.get("targetInstance", op["instance"]),
                                    mig.get("targetSchema", op["schema"]["name"]),
                                    mig.get("operator", ""),
                                    Jsonb(mig.get("mapping") or {}),
                                    Jsonb(mig.get("report") or {}),
                                ))
                            entry = {"op": "store", "database": op["database"], "instance": op["instance"],
                                     "namespace": ns, "tables": tables}
                            if mig:
                                entry["migration"] = {
                                    "operator": mig.get("operator"),
                                    "sourceSchema": mig.get("sourceSchema"),
                                    "targetSchema": mig.get("targetSchema"),
                                }
                            report.append(entry)
                        else:
                            existed = self._drop(cursor, ns, op["instance"])
                            report.append({"op": "drop", "database": op["database"], "instance": op["instance"],
                                           "namespace": ns, "existed": existed})
            except psycopg.Error as exc:
                raise StoreError(str(exc).strip()) from exc
        return report

    def load(self, database, instance):
        ns = namespace(self.owner, database)
        with connect(self._url) as connection, connection.cursor() as cursor:
            if not self._exists(cursor, ns):
                return None
            cursor.execute(sql.SQL("SELECT definition FROM {} WHERE instance = %s").format(sql.Identifier(ns, CATALOG)), (instance,))
            row = cursor.fetchone()
            if row is None:
                return None
            definition = row[0]
            rows = {}
            for entity in definition["entities"]:
                cols = [fk for fk, (src, _) in definition["fks"].items() if src == entity]
                cols += [a for a, (src, _) in definition["attrs"].items() if src == entity]
                cursor.execute(sql.SQL("SELECT {} FROM {} ORDER BY id").format(
                    sql.SQL(", ").join(sql.Identifier(c) for c in ["id", *cols]),
                    sql.Identifier(ns, table_name(instance, entity)),
                ))
                rows[entity] = {r[0]: dict(zip(cols, r[1:])) for r in cursor.fetchall()}
            return {"schema": definition, "rows": rows}

    # -- management API ----------------------------------------------------------

    def overview(self):
        prefix = f"qnb_{self.owner}_"
        databases = []
        with connect(self._url) as connection, connection.cursor() as cursor:
            cursor.execute(
                "SELECT nspname FROM pg_namespace WHERE starts_with(nspname, %s) ORDER BY nspname", (prefix,))
            for (ns,) in cursor.fetchall():
                name = ns[len(prefix):]
                if not DB_NAME_RE.match(name) or not self._exists(cursor, ns):
                    continue
                cursor.execute(sql.SQL(
                    "SELECT instance, schema_name, definition, origin, row_counts, updated_at FROM {} ORDER BY instance"
                ).format(sql.Identifier(ns, CATALOG)))
                instances = [{
                    "name": inst, "schema": schema_name, "definition": definition, "origin": origin,
                    "rowCounts": counts, "updatedAt": updated.isoformat(),
                    "tables": [table_name(inst, e) for e in definition["entities"]],
                } for inst, schema_name, definition, origin, counts, updated in cursor.fetchall()]
                mig_rows = self._read_migrations(cursor, ns, 20)
                databases.append({"name": name, "namespace": ns, "instances": instances, "migrations": mig_rows})
        return databases

    def _read_migrations(self, cursor, ns, limit=50):
        if not self._migrations_exists(cursor, ns):
            return []
        cursor.execute(sql.SQL("""
            SELECT id, source_db, source_instance, source_schema,
                   target_instance, target_schema, operator, mapping_def, summary, created_at
            FROM {} ORDER BY id DESC LIMIT %s
        """).format(sql.Identifier(ns, MIGRATIONS)), (int(limit),))
        return [{
            "id": mid,
            "sourceDatabase": sdb,
            "sourceInstance": sinst,
            "sourceSchema": sschema,
            "targetInstance": tinst,
            "targetSchema": tschema,
            "operator": operator,
            "mapping": mdef,
            "summary": summary,
            "createdAt": created.isoformat(),
        } for mid, sdb, sinst, sschema, tinst, tschema, operator, mdef, summary, created in cursor.fetchall()]

    def migrations(self, database, limit=50):
        ns = namespace(self.owner, database)
        with connect(self._url) as connection, connection.cursor() as cursor:
            if not self._exists(cursor, ns):
                raise StoreError("해당 데이터베이스가 없습니다.")
            return self._read_migrations(cursor, ns, max(1, min(200, int(limit))))

    def rows(self, database, instance, entity, offset=0, limit=100):
        ns = namespace(self.owner, database)
        record = self._definition(ns, instance)
        if entity not in record["entities"]:
            raise StoreError(f"`{instance}`에 entity `{entity}`가 없습니다.")
        cols = [fk for fk, (src, _) in record["fks"].items() if src == entity]
        cols += [a for a, (src, _) in record["attrs"].items() if src == entity]
        with connect(self._url) as connection, connection.cursor() as cursor:
            cursor.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(ns, table_name(instance, entity))))
            total = cursor.fetchone()[0]
            cursor.execute(sql.SQL("SELECT {} FROM {} ORDER BY id OFFSET %s LIMIT %s").format(
                sql.SQL(", ").join(sql.Identifier(c) for c in ["id", *cols]),
                sql.Identifier(ns, table_name(instance, entity)),
            ), (offset, limit))
            data = [list(r) for r in cursor.fetchall()]
        return {"columns": ["id", *cols], "rows": data, "total": total, "offset": offset}

    def check(self, database, instance):
        """Re-run the path equations inside the database (foreign keys are enforced by PostgreSQL)."""
        ns = namespace(self.owner, database)
        self._definition(ns, instance)
        with connect(self._url) as connection, connection.cursor() as cursor:
            cursor.execute(sql.SQL("SELECT equation, entity, row_id, lhs, rhs FROM {} LIMIT 200").format(
                sql.Identifier(ns, violations_view(instance))))
            broken = [dict(zip(("equation", "entity", "row", "lhs", "rhs"), r)) for r in cursor.fetchall()]
        return {"ok": not broken, "violations": broken}

    def drop(self, database, instance):
        return self.apply([{"op": "drop", "database": database, "instance": instance}])[0]

    def _definition(self, ns, instance):
        with connect(self._url) as connection, connection.cursor() as cursor:
            if not self._exists(cursor, ns):
                raise StoreError("해당 데이터베이스가 없습니다.")
            cursor.execute(sql.SQL("SELECT definition FROM {} WHERE instance = %s").format(sql.Identifier(ns, CATALOG)), (instance,))
            row = cursor.fetchone()
        if row is None:
            raise StoreError(f"저장된 인스턴스 `{instance}`가 없습니다.")
        return row[0]


def Session(owner, url=None):  # noqa: N802 - kept as the constructor-like name callers use
    """The account's store on the configured backend (PostgreSQL, or MySQL with QNB_PERSISTENCE=mysql)."""
    if mysql():
        from . import catdb_mysql
        return catdb_mysql.Session(owner, url)
    return PostgresSession(owner, url)


def session_for(owner):
    """Return the account's store session, or None when no categorical database is designated."""
    return Session(owner) if configured() else None


def postgres_namespaces(url):
    """Every (owner, database) on a PostgreSQL categorical store."""
    import re
    with connect(url) as connection:
        names = [r[0] for r in connection.execute(
            "SELECT nspname FROM pg_namespace WHERE nspname LIKE 'qnb\\_%' ESCAPE '\\'").fetchall()]
    found = [re.match(r"^qnb_(\d+)_([a-z][a-z0-9_]{0,23})$", n) for n in names]
    return sorted((int(m.group(1)), m.group(2)) for m in found if m)

