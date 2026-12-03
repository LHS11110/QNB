"""Categorical database instances on MySQL (``QNB_PERSISTENCE=mysql``); see catdb_store for PostgreSQL.

Same model and interface as the PostgreSQL store: each account and declared ``database <name>``
owns one MySQL database ``qnb_<account>_<name>``; instance ``I`` becomes one table ``I.<Entity>`` per
entity (``id`` primary key, foreign keys to the target entity's table, typed attribute columns), the
view ``I$violations`` recomputes the path equations inside the database, and ``_qnb_instances`` /
``_qnb_migrations`` are the catalog.

Two MySQL differences are handled here:

* foreign keys cannot be deferred: rows are loaded with ``FOREIGN_KEY_CHECKS = 0`` and every foreign
  key is then checked with a query before the run is accepted; afterwards MySQL enforces them;
* DDL commits implicitly, so a run cannot be one transaction: an instance being replaced is first
  renamed aside (``RENAME TABLE`` is atomic and keeps its foreign keys), the new tables are built and
  checked, the catalog rows are written in one transaction at the end, and only then are the old
  tables dropped. If any step fails, the steps done so far are undone in reverse, so nothing changes.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
import re
import secrets

from . import appdb
from .catdb import DB_NAME_RE, TYPES
from .catdb_store import StoreError  # the error the API layer catches, whichever store raised it

LOG = logging.getLogger(__name__)
SQL_TYPES = {"String": "LONGTEXT", "Int": "BIGINT", "Float": "DOUBLE", "Bool": "BOOLEAN"}
ID_TYPE = "VARCHAR(512)"  # a primary key needs a bounded length (utf8mb4: 2048 bytes < InnoDB's 3072)
ID_MAX = 512
CATALOG = "_qnb_instances"
MIGRATIONS = "_qnb_migrations"
MAX_IDENTIFIER = 64
OLD_PREFIX = "_qnb_old_"
NAMESPACE_RE = re.compile(r"^qnb_(\d+)_([a-z][a-z0-9_]{0,23})$")
BATCH = 500
assert set(SQL_TYPES) == set(TYPES)


def q(name):
    return "`" + name.replace("`", "``") + "`"


def qn(ns, name):
    return f"{q(ns)}.{q(name)}"


def literal(text):
    """A MySQL string literal (for view definitions, which take no parameters)."""
    return "'" + str(text).replace("\\", "\\\\").replace("'", "''") + "'"


def connect(url):
    try:
        conn = appdb.MYSQL.connect(url, timeout=5, default_database=None)
        with conn.cursor() as cursor:
            cursor.execute("SET SESSION max_execution_time = 15000")  # SELECTs; like statement_timeout
        return conn
    except appdb.MYSQL.Error as exc:
        raise StoreError(f"범주형 데이터베이스에 연결하지 못했습니다: {exc}") from exc


def namespace(owner, database):
    if not isinstance(database, str) or not DB_NAME_RE.match(database):
        raise StoreError("데이터베이스 이름은 영문 소문자로 시작하는 24자 이하의 소문자·숫자·`_`여야 합니다.")
    return f"qnb_{int(owner)}_{database}"


def table_name(instance, entity):
    name = f"{instance}.{entity}"
    if len(name) > MAX_IDENTIFIER:
        raise StoreError(f"테이블 이름 `{name}`이 MySQL 식별자 한도({MAX_IDENTIFIER}자)를 넘습니다.")
    return name


def violations_view(instance):
    name = f"{instance}$violations"
    if len(name) > MAX_IDENTIFIER:
        raise StoreError(f"인스턴스 이름 `{instance}`이 너무 깁니다.")
    return name


def _columns(definition, entity):
    cols = [fk for fk, (src, _) in definition["fks"].items() if src == entity]
    cols += [a for a, (src, _) in definition["attrs"].items() if src == entity]
    return cols


def _bools(definition, entity):
    return {a for a, (src, ty) in definition["attrs"].items() if src == entity and ty == "Bool"}


def _path_sql(ns, instance, definition, entity, path, aliases):
    """Return (joins, expression) evaluating a schema path from alias t0 of ``entity``."""
    joins = []
    current_alias = "t0"
    for step in path:
        if step in definition["fks"]:
            target = definition["fks"][step][1]
            alias = f"t{len(aliases)}"
            aliases.append(alias)
            joins.append(f"LEFT JOIN {qn(ns, table_name(instance, target))} {q(alias)} "
                         f"ON {q(alias)}.id = {q(current_alias)}.{q(step)}")
            current_alias = alias
        else:
            return joins, f"{q(current_alias)}.{q(step)}"
    return joins, f"{q(current_alias)}.id"


def violations_sql(ns, instance, definition):
    parts = []
    for eq in definition["equations"]:
        aliases = ["t0"]
        lj, lexpr = _path_sql(ns, instance, definition, eq["entity"], eq["lhs"], aliases)
        rj, rexpr = _path_sql(ns, instance, definition, eq["entity"], eq["rhs"], aliases)
        # NOT (a <=> b) is PostgreSQL's a IS DISTINCT FROM b (NULL-safe)
        parts.append(
            f"SELECT CAST({literal(eq['name'])} AS CHAR) AS equation, CAST({literal(eq['entity'])} AS CHAR) AS entity, "
            f"t0.id AS row_id, CAST(({lexpr}) AS CHAR) AS lhs, CAST(({rexpr}) AS CHAR) AS rhs "
            f"FROM {qn(ns, table_name(instance, eq['entity']))} t0 {' '.join(lj + rj)} "
            f"WHERE NOT (({lexpr}) <=> ({rexpr}))")
    if not parts:
        return ("SELECT CAST(NULL AS CHAR) AS equation, CAST(NULL AS CHAR) AS entity, CAST(NULL AS CHAR) AS row_id, "
                "CAST(NULL AS CHAR) AS lhs, CAST(NULL AS CHAR) AS rhs FROM DUAL WHERE FALSE")
    return " UNION ALL ".join(parts)


def _utc(iso):
    """A stored time (ISO text, with or without a zone) as naive UTC for a TIMESTAMP column."""
    moment = datetime.fromisoformat(iso)
    return moment.astimezone(timezone.utc).replace(tzinfo=None) if moment.tzinfo else moment


def _json(value):
    return json.loads(value) if isinstance(value, (str, bytes)) else value


class Session:
    """The MySQL store as seen by one account (same interface as catdb_store.Session)."""

    def __init__(self, owner, url=None):
        self.owner = int(owner)
        self._url = url

    def _connect(self):
        if self._url is None:
            from .catdb_store import dsn
            self._url = dsn()
        return connect(self._url)

    # -- helpers ----------------------------------------------------------------

    @staticmethod
    def _ensure(cursor, ns):
        cursor.execute(f"CREATE DATABASE IF NOT EXISTS {q(ns)} CHARACTER SET utf8mb4 COLLATE utf8mb4_bin")
        cursor.execute(f"""
            CREATE TABLE IF NOT EXISTS {qn(ns, CATALOG)} (
                instance VARCHAR(255) PRIMARY KEY,
                schema_name VARCHAR(255) NOT NULL,
                definition JSON NOT NULL,
                origin VARCHAR(64) NOT NULL,
                row_counts JSON NOT NULL,
                updated_at TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
            ) ENGINE=InnoDB""")
        cursor.execute(f"""
            CREATE TABLE IF NOT EXISTS {qn(ns, MIGRATIONS)} (
                id BIGINT AUTO_INCREMENT PRIMARY KEY,
                source_db TEXT NOT NULL,
                source_instance TEXT NOT NULL,
                source_schema TEXT NOT NULL,
                target_instance TEXT NOT NULL,
                target_schema TEXT NOT NULL,
                operator TEXT NOT NULL,
                mapping_def JSON NOT NULL,
                summary JSON NOT NULL,
                created_at TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
            ) ENGINE=InnoDB""")

    @staticmethod
    def _exists(cursor, ns, table=CATALOG):
        cursor.execute("SELECT count(*) FROM information_schema.tables WHERE table_schema = %s AND table_name = %s",
                       (ns, table))
        return bool(cursor.fetchone()[0])

    @staticmethod
    def _stored_definition(cursor, ns, instance):
        cursor.execute(f"SELECT definition FROM {qn(ns, CATALOG)} WHERE instance = %s", (instance,))
        row = cursor.fetchone()
        return _json(row[0]) if row else None

    def _lock(self, cursor):
        cursor.execute("SELECT GET_LOCK(%s, 15)", (f"qnb_catdb_{self.owner}",))
        if cursor.fetchone()[0] != 1:
            raise StoreError("다른 저장 작업이 끝나지 않았습니다. 잠시 후 다시 시도하세요.")

    def _unlock(self, cursor):
        cursor.execute("SELECT RELEASE_LOCK(%s)", (f"qnb_catdb_{self.owner}",))

    @staticmethod
    def _build(cursor, ns, op, undo):
        """Create, fill and check the tables and view of one stored instance."""
        instance, definition, rows = op["instance"], op["schema"], op["rows"]
        names = {entity: table_name(instance, entity) for entity in definition["entities"]}
        for entity in definition["entities"]:
            columns = [f"id {ID_TYPE} PRIMARY KEY"]
            for fk, (src, dst) in definition["fks"].items():
                if src == entity:
                    columns.append(f"{q(fk)} {ID_TYPE} NOT NULL")
            for attr, (src, ty) in definition["attrs"].items():
                if src == entity:
                    columns.append(f"{q(attr)} {SQL_TYPES[ty]}")
            for fk, (src, dst) in definition["fks"].items():
                if src == entity:  # explicit names: auto names (<table>_ibfk_N) would cap table names at ~56
                    columns.append(f"CONSTRAINT {q('qnbfk_' + secrets.token_hex(8))} FOREIGN KEY ({q(fk)}) "
                                   f"REFERENCES {qn(ns, names[dst])} (id)")
            comment = f"QNB categorical instance {instance} : {definition['name']}, entity {entity}"[:2048]
            cursor.execute(f"CREATE TABLE {qn(ns, names[entity])} ({', '.join(columns)}) "
                           f"ENGINE=InnoDB COMMENT={literal(comment)}")
            undo.append(f"DROP TABLE IF EXISTS {qn(ns, names[entity])}")
        counts = {}
        for entity in definition["entities"]:
            cols = _columns(definition, entity)
            table = rows.get(entity, {})
            counts[entity] = len(table)
            values = []
            for rid, row in table.items():
                ids = [rid, *(row.get(fk) for fk in cols if fk in definition["fks"])]
                if any(isinstance(v, str) and len(v) > ID_MAX for v in ids):
                    raise StoreError(f"`{instance}.{entity}`의 행 id가 {ID_MAX}자를 넘습니다.")
                values.append([rid, *(row.get(c) for c in cols)])
            insert = (f"INSERT INTO {qn(ns, names[entity])} ({', '.join(q(c) for c in ['id', *cols])}) "
                      f"VALUES ({', '.join('%s' for _ in range(len(cols) + 1))})")
            for start in range(0, len(values), BATCH):
                cursor.executemany(insert, values[start:start + BATCH])
        # what PostgreSQL checks at commit (deferred foreign keys), checked here explicitly
        for fk, (src, dst) in definition["fks"].items():
            cursor.execute(f"SELECT c.id, c.{q(fk)} FROM {qn(ns, names[src])} c LEFT JOIN {qn(ns, names[dst])} p "
                           f"ON p.id = c.{q(fk)} WHERE p.id IS NULL LIMIT 1")
            dangling = cursor.fetchone()
            if dangling:
                raise StoreError(f"`{instance}`의 `{src} {dangling[0]}`.{fk} = `{dangling[1]}`가 `{dst}`에 없습니다.")
        view = violations_view(instance)
        cursor.execute(f"CREATE VIEW {qn(ns, view)} AS {violations_sql(ns, instance, definition)}")
        undo.append(f"DROP VIEW IF EXISTS {qn(ns, view)}")
        cursor.execute(f"SELECT equation, entity, row_id FROM {qn(ns, view)} LIMIT 1")
        broken = cursor.fetchone()
        if broken:
            raise StoreError(f"저장한 `{instance}`의 `{broken[1]} {broken[2]}`가 경로 등식 `{broken[0]}`을 만족하지 않습니다.")
        return counts, [names[e] for e in definition["entities"]]

    @staticmethod
    def _retire(cursor, ns, instance, definition, undo, cleanup):
        """Move an instance's tables aside (restored by undo, dropped by cleanup once the run succeeds)."""
        view = violations_view(instance)
        cursor.execute(f"DROP VIEW IF EXISTS {qn(ns, view)}")
        undo.append(f"CREATE OR REPLACE VIEW {qn(ns, view)} AS {violations_sql(ns, instance, definition)}")
        pairs = []
        for entity in definition["entities"]:
            name = table_name(instance, entity)
            if Session._exists(cursor, ns, name):
                pairs.append((name, f"{OLD_PREFIX}{secrets.token_hex(6)}"))
        if pairs:
            cursor.execute("RENAME TABLE " + ", ".join(f"{qn(ns, a)} TO {qn(ns, b)}" for a, b in pairs))
            # undo runs in reverse: drop what was built in its place first, then rename back
            undo.append("RENAME TABLE " + ", ".join(f"{qn(ns, b)} TO {qn(ns, a)}" for a, b in pairs))
            cleanup.extend(qn(ns, b) for _, b in pairs)

    # -- interface used by the `.cat` checker ----------------------------------

    def apply(self, plan):
        """Apply store/drop operations; nothing changes if any step fails."""
        report, undo, cleanup, catalog = [], [], [], []
        current = {}  # (ns, instance) -> definition the run has left in place (None: none)
        conn = self._connect()
        cursor = conn.cursor()
        try:
            self._lock(cursor)
            cursor.execute("SET SESSION FOREIGN_KEY_CHECKS = 0")
            try:
                for op in plan:
                    ns = namespace(self.owner, op["database"])
                    instance = op["instance"]
                    self._ensure(cursor, ns)
                    key = (ns, instance)
                    if key not in current:
                        current[key] = self._stored_definition(cursor, ns, instance)
                    existed = current[key] is not None
                    if existed:
                        self._retire(cursor, ns, instance, current[key], undo, cleanup)
                        current[key] = None
                    catalog.append((f"DELETE FROM {qn(ns, CATALOG)} WHERE instance = %s", (instance,)))
                    if op["op"] != "store":
                        report.append({"op": "drop", "database": op["database"], "instance": instance,
                                       "namespace": ns, "existed": existed})
                        continue
                    counts, tables = self._build(cursor, ns, op, undo)
                    current[key] = op["schema"]
                    catalog.append((
                        f"INSERT INTO {qn(ns, CATALOG)} (instance, schema_name, definition, origin, row_counts) "
                        "VALUES (%s, %s, %s, %s, %s)",
                        (instance, op["schema"]["name"], json.dumps(op["schema"], ensure_ascii=False),
                         op.get("origin", "literal"), json.dumps(counts))))
                    mig = op.get("migration")
                    if mig:
                        catalog.append((
                            f"INSERT INTO {qn(ns, MIGRATIONS)} (source_db, source_instance, source_schema, "
                            "target_instance, target_schema, operator, mapping_def, summary) "
                            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                            (mig.get("sourceDatabase", ""), mig.get("sourceInstance", ""), mig.get("sourceSchema", ""),
                             mig.get("targetInstance", instance), mig.get("targetSchema", op["schema"]["name"]),
                             mig.get("operator", ""), json.dumps(mig.get("mapping") or {}, ensure_ascii=False),
                             json.dumps(mig.get("report") or {}, ensure_ascii=False))))
                    entry = {"op": "store", "database": op["database"], "instance": instance,
                             "namespace": ns, "tables": tables}
                    if mig:
                        entry["migration"] = {"operator": mig.get("operator"), "sourceSchema": mig.get("sourceSchema"),
                                              "targetSchema": mig.get("targetSchema")}
                    report.append(entry)
                conn.begin()  # the catalog changes are the only transactional part: all or nothing
                for statement, params in catalog:
                    cursor.execute(statement, params)
                conn.commit()
            except Exception as exc:
                try:
                    conn.rollback()
                except appdb.MYSQL.Error:
                    pass
                for statement in reversed(undo):
                    try:
                        cursor.execute(statement)
                    except appdb.MYSQL.Error as undo_error:  # keep undoing the rest
                        LOG.error("categorical store undo failed (%s): %s", statement[:120], undo_error)
                if isinstance(exc, StoreError):
                    raise
                if isinstance(exc, appdb.MYSQL.Error):
                    raise StoreError(str(exc).strip()) from exc
                raise
            for name in cleanup:
                try:
                    cursor.execute(f"DROP TABLE IF EXISTS {name}")
                except appdb.MYSQL.Error as error:
                    LOG.warning("could not drop retired table %s: %s", name, error)
            return report
        finally:
            try:
                cursor.execute("SET SESSION FOREIGN_KEY_CHECKS = 1")
                self._unlock(cursor)
            except appdb.MYSQL.Error:
                pass
            conn.close()

    def load(self, database, instance):
        ns = namespace(self.owner, database)
        conn = self._connect()
        try:
            with conn.cursor() as cursor:
                if not self._exists(cursor, ns):
                    return None
                definition = self._stored_definition(cursor, ns, instance)
                if definition is None:
                    return None
                rows = {}
                for entity in definition["entities"]:
                    cols = _columns(definition, entity)
                    bools = _bools(definition, entity)
                    cursor.execute(f"SELECT {', '.join(q(c) for c in ['id', *cols])} "
                                   f"FROM {qn(ns, table_name(instance, entity))} ORDER BY id")
                    rows[entity] = {r[0]: {c: (bool(v) if c in bools and v is not None else v)
                                           for c, v in zip(cols, r[1:])} for r in cursor.fetchall()}
                return {"schema": definition, "rows": rows}
        finally:
            conn.close()

    # -- management API ----------------------------------------------------------

    def overview(self):
        prefix = f"qnb_{self.owner}_"
        databases = []
        conn = self._connect()
        try:
            with conn.cursor() as cursor:
                cursor.execute("SELECT schema_name FROM information_schema.schemata WHERE schema_name LIKE %s "
                               "ORDER BY schema_name", (prefix.replace("_", "\\_") + "%",))
                for (ns,) in cursor.fetchall():
                    name = ns[len(prefix):]
                    if not DB_NAME_RE.match(name) or not self._exists(cursor, ns):
                        continue
                    cursor.execute(f"SELECT instance, schema_name, definition, origin, row_counts, updated_at "
                                   f"FROM {qn(ns, CATALOG)} ORDER BY instance")
                    instances = []
                    for inst, schema_name, definition, origin, counts, updated in cursor.fetchall():
                        definition = _json(definition)
                        instances.append({
                            "name": inst, "schema": schema_name, "definition": definition, "origin": origin,
                            "rowCounts": _json(counts), "updatedAt": updated.isoformat(),
                            "tables": [table_name(inst, e) for e in definition["entities"]],
                        })
                    databases.append({"name": name, "namespace": ns, "instances": instances,
                                      "migrations": self._read_migrations(cursor, ns, 20)})
        finally:
            conn.close()
        return databases

    def _read_migrations(self, cursor, ns, limit=50):
        if not self._exists(cursor, ns, MIGRATIONS):
            return []
        cursor.execute(f"""
            SELECT id, source_db, source_instance, source_schema,
                   target_instance, target_schema, operator, mapping_def, summary, created_at
            FROM {qn(ns, MIGRATIONS)} ORDER BY id DESC LIMIT %s""", (int(limit),))
        return [{
            "id": mid, "sourceDatabase": sdb, "sourceInstance": sinst, "sourceSchema": sschema,
            "targetInstance": tinst, "targetSchema": tschema, "operator": operator,
            "mapping": _json(mdef), "summary": _json(summary), "createdAt": created.isoformat(),
        } for mid, sdb, sinst, sschema, tinst, tschema, operator, mdef, summary, created in cursor.fetchall()]

    def migrations(self, database, limit=50):
        ns = namespace(self.owner, database)
        conn = self._connect()
        try:
            with conn.cursor() as cursor:
                if not self._exists(cursor, ns):
                    raise StoreError("해당 데이터베이스가 없습니다.")
                return self._read_migrations(cursor, ns, max(1, min(200, int(limit))))
        finally:
            conn.close()

    def rows(self, database, instance, entity, offset=0, limit=100):
        ns = namespace(self.owner, database)
        record = self._definition(ns, instance)
        if entity not in record["entities"]:
            raise StoreError(f"`{instance}`에 entity `{entity}`가 없습니다.")
        cols = _columns(record, entity)
        bools = {i + 1 for i, c in enumerate(cols) if c in _bools(record, entity)}
        conn = self._connect()
        try:
            with conn.cursor() as cursor:
                cursor.execute(f"SELECT count(*) FROM {qn(ns, table_name(instance, entity))}")
                total = cursor.fetchone()[0]
                cursor.execute(f"SELECT {', '.join(q(c) for c in ['id', *cols])} FROM "
                               f"{qn(ns, table_name(instance, entity))} ORDER BY id LIMIT %s OFFSET %s", (limit, offset))
                data = [[bool(v) if i in bools and v is not None else v for i, v in enumerate(r)]
                        for r in cursor.fetchall()]
        finally:
            conn.close()
        return {"columns": ["id", *cols], "rows": data, "total": total, "offset": offset}

    def check(self, database, instance):
        """Re-run the path equations inside the database (foreign keys are enforced by MySQL)."""
        ns = namespace(self.owner, database)
        self._definition(ns, instance)
        conn = self._connect()
        try:
            with conn.cursor() as cursor:
                cursor.execute(f"SELECT equation, entity, row_id, lhs, rhs FROM {qn(ns, violations_view(instance))} LIMIT 200")
                broken = [dict(zip(("equation", "entity", "row", "lhs", "rhs"), r)) for r in cursor.fetchall()]
        finally:
            conn.close()
        return {"ok": not broken, "violations": broken}

    def drop(self, database, instance):
        return self.apply([{"op": "drop", "database": database, "instance": instance}])[0]

    def _definition(self, ns, instance):
        conn = self._connect()
        try:
            with conn.cursor() as cursor:
                if not self._exists(cursor, ns):
                    raise StoreError("해당 데이터베이스가 없습니다.")
                definition = self._stored_definition(cursor, ns, instance)
        finally:
            conn.close()
        if definition is None:
            raise StoreError(f"저장된 인스턴스 `{instance}`가 없습니다.")
        return definition


# ---------------------------------------------------------------- whole-store copies


def namespaces(url):
    """Every (owner, database) on a MySQL categorical store."""
    conn = connect(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT schema_name FROM information_schema.schemata WHERE schema_name LIKE 'qnb\\_%'")
            found = [NAMESPACE_RE.match(r[0]) for r in cursor.fetchall()]
    finally:
        conn.close()
    return sorted((int(m.group(1)), m.group(2)) for m in found if m)


def drop_all(url):
    conn = connect(url)
    try:
        with conn.cursor() as cursor:
            for owner, database in namespaces(url):
                cursor.execute(f"DROP DATABASE IF EXISTS {q(namespace(owner, database))}")
    finally:
        conn.close()


def copy_into(source_sessions, target_url):
    """Store every instance (rows, schema, origin) and migration record of ``source_sessions`` —
    {owner: session} of either store — into the MySQL store at ``target_url``. Returns the count."""
    copied = 0
    for owner, source in source_sessions.items():
        target = Session(owner, target_url)
        for db in source.overview():
            for inst in db["instances"]:
                data = source.load(db["name"], inst["name"])
                target.apply([{"op": "store", "database": db["name"], "instance": inst["name"],
                               "schema": data["schema"], "rows": data["rows"], "origin": inst["origin"]}])
                copied += 1
            history = source.migrations(db["name"], limit=200) if db["migrations"] else []
            if history:
                conn = connect(target_url)
                try:
                    with conn.cursor() as cursor:
                        ns = namespace(owner, db["name"])
                        for m in reversed(history):  # oldest first, keeping their order and time
                            cursor.execute(
                                f"INSERT INTO {qn(ns, MIGRATIONS)} (source_db, source_instance, source_schema, "
                                "target_instance, target_schema, operator, mapping_def, summary, created_at) "
                                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                                (m["sourceDatabase"], m["sourceInstance"], m["sourceSchema"], m["targetInstance"],
                                 m["targetSchema"], m["operator"], json.dumps(m["mapping"], ensure_ascii=False),
                                 json.dumps(m["summary"], ensure_ascii=False), _utc(m["createdAt"])))
                finally:
                    conn.close()
    return copied
