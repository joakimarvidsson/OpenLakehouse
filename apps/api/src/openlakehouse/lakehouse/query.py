"""SQL execution on DuckDB attached to the Polaris Iceberg REST catalog.

Each access level (read/write) has its own long-lived DuckDB database whose ``lakehouse``
catalog is attached with that level's Polaris principal. Every query runs on its own cursor
so it can be interrupted (cancel / timeout) independently.

Hardening applied to every engine database:
* local and HTTP file systems are disabled (no reading server files, no SSRF via read_csv('http://…'));
* extension auto-install/auto-load is disabled and the configuration is locked after setup;
* statements that change engine state (ATTACH, INSTALL/LOAD, SET, PRAGMA, COPY, EXPORT, secrets…)
  are rejected before execution;
* write statements are only accepted for write access — and Polaris independently rejects
  commits made with the read-only principal.
"""

from __future__ import annotations

import base64
import datetime as dt
import decimal
import logging
import math
import re
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, TypeVar

import duckdb

from .. import tracing
from ..config import get_settings
from .catalog import Access, catalog_properties, user_principals_enabled

if TYPE_CHECKING:
    from ..security import Principal

log = logging.getLogger(__name__)
T = TypeVar("T")

CATALOG_ALIAS = "lakehouse"

# DuckDB 2.0 changed what some SQL means. Saved models, dashboards and tests keep their results within version 1.x of
# OpenLakehouse (ADR-0089): x // 0 and x % 0 are NULL, `~` matches the whole text, and `x -> x + 1` is still a lambda.
AS_BEFORE = {
    "error_on_division_by_zero": "false",
    "regex_match_operator_semantics": "full",
    "lambda_syntax": "enable_single_arrow",
}


# Kilometers between two places along the surface of the earth, from degrees (ADR-0185). NULL if a place is not known.
DISTANCE_KM = """
CREATE MACRO distance_km(lat_a, lon_a, lat_b, lon_b) AS 2 * 6371.0088 * asin(sqrt(
    sin(radians(lat_b - lat_a) / 2) ** 2
    + cos(radians(lat_a)) * cos(radians(lat_b)) * sin(radians(lon_b - lon_a) / 2) ** 2)::DECIMAL(18, 17)::DOUBLE)"""


def connect(config: dict[str, Any] | None = None) -> duckdb.DuckDBPyConnection:
    """An in-memory DuckDB in which SQL written by users means what it did when they wrote it."""
    con = duckdb.connect(":memory:", config=config or {})
    con.execute(DISTANCE_KM)
    for name, value in AS_BEFORE.items():
        con.execute(f"SET {name} = '{value}'")
    return con


def evaluation_connection() -> duckdb.DuckDBPyConnection:
    """In-memory fixtures only. Model-proposed queries must never resolve paths, extensions or HTTP URLs."""
    con = connect(
        {
            "enable_external_access": False,
            "autoinstall_known_extensions": False,
            "autoload_known_extensions": False,
            "allow_community_extensions": False,
            "threads": 1,
            "memory_limit": "256MB",
            "max_temp_directory_size": "0B",
        }
    )
    con.execute("SET lock_configuration=true")
    return con


ST = duckdb.StatementType
READ_TYPES = {ST.SELECT, ST.EXPLAIN}
WRITE_TYPES = (
    {ST.INSERT, ST.UPDATE, ST.DELETE, ST.CREATE, ST.DROP, ST.ALTER, ST.MERGE_INTO}
    if hasattr(ST, "MERGE_INTO")
    else {ST.INSERT, ST.UPDATE, ST.DELETE, ST.CREATE, ST.DROP, ST.ALTER}
)


# Write statements must target the lakehouse catalog: the engine's in-memory database is
# shared between users of the same access level, so local tables/views/macros/secrets are refused.
_WRITE_TARGET = re.compile(
    r"^\s*(insert\s+(or\s+\w+\s+)?into|update|delete\s+from|merge\s+into"
    r"|create\s+(or\s+replace\s+)?(table|view|schema)(\s+if\s+not\s+exists)?"
    r"|drop\s+(table|view|schema)(\s+if\s+exists)?|alter\s+table(\s+if\s+exists)?)\s+" + "lakehouse" + r"\.",
    re.IGNORECASE,
)


class SqlRejected(ValueError):
    """The statement is not permitted for this caller."""


@dataclass
class QueryResult:
    query_id: str
    columns: list[dict[str, str]]
    rows: list[list[Any]]
    row_count: int
    truncated: bool
    elapsed_ms: int
    statement_type: str
    engine: str = "duckdb"


def classify(sql: str) -> list[duckdb.StatementType]:
    try:
        stmts = duckdb.extract_statements(sql)
    except duckdb.ParserException as e:
        raise SqlRejected(f"SQL parse error: {e}") from None
    if not stmts:
        raise SqlRejected("Empty SQL")
    return [s.type for s in stmts]


# Table functions that change the engine from within a SELECT. The locked configuration stops most of them already.
_ENGINE_FUNCTION = re.compile(
    r"\b(\w*_external_resource(_type)?|\w+_grammar_extension|(enable|disable)_(logging|profiling)|truncate_duckdb_logs)"
    r"\"?\s*\(",
    re.I,
)


def check_allowed(sql: str, access: Access) -> str:
    types = classify(sql)
    if len(types) != 1:
        raise SqlRejected("Submit one statement at a time")
    if m := _ENGINE_FUNCTION.search(sql):
        raise SqlRejected(f"The function {m[1]} is not permitted through the SQL service")
    t = types[0]
    if t in READ_TYPES:
        return t.name.lower()
    if t in WRITE_TYPES:
        if access != "write":
            raise SqlRejected(f"{t.name} statements require the engineer role (read-only access)")
        body = re.sub(r"^(\s*--[^\n]*\n|\s*/\*.*?\*/)*", "", sql, flags=re.S)
        if not _WRITE_TARGET.match(body):
            raise SqlRejected("Write statements must target a table in the 'lakehouse' catalog")
        return t.name.lower()
    raise SqlRejected(f"{t.name} statements are not permitted through the SQL service")


_CTAS = re.compile(
    r"^\s*create\s+table\s+(?P<ine>if\s+not\s+exists\s+)?"
    r"(?P<table>lakehouse\.(?:\w+|\"[^\"]+\")\.(?:\w+|\"[^\"]+\"))\s+as\b(?P<query>.*)$",
    re.I | re.S,
)
# Column types that a query can return but an Iceberg table cannot store, and what holds all their values.
_STORED_AS = {
    "TINYINT": "INTEGER",
    "SMALLINT": "INTEGER",
    "UTINYINT": "INTEGER",
    "USMALLINT": "INTEGER",
    "UINTEGER": "BIGINT",
    "UBIGINT": "DECIMAL(20,0)",
    "HUGEINT": "DECIMAL(38,0)",
    "UHUGEINT": "DECIMAL(38,0)",
    "TIMESTAMP_S": "TIMESTAMP",
    "TIMESTAMP_MS": "TIMESTAMP",
    "TIMESTAMP_NS": "TIMESTAMP",  # needs table format 3, and ours are 2 (ADR-0002)
    '"NULL"': "INTEGER",
}


@dataclass(frozen=True)
class CreateAs:
    table: str
    query: str
    if_not_exists: bool


def create_as(sql: str) -> CreateAs | None:
    """The parts of a plain ``CREATE TABLE [IF NOT EXISTS] lakehouse.<schema>.<table> AS <query>``. DuckDB's own version
    needs the local file system for Iceberg tables, which is switched off (ADR-0014), so it is run in two steps."""
    m = _CTAS.match(re.sub(r"^(\s*--[^\n]*\n|\s*/\*.*?\*/)*", "", sql, flags=re.S))
    if m is None:
        return None
    query = m["query"].strip().rstrip(";").rstrip()
    try:
        if classify(query) != [ST.SELECT]:
            return None
    except SqlRejected:
        return None
    return CreateAs(m["table"], query, bool(m["ine"]))


def named_parameters(sql: str) -> set[str]:
    """Names of the ``$name`` parameters a single DuckDB statement uses (string literals are ignored)."""
    try:
        stmts = duckdb.extract_statements(sql)
    except duckdb.ParserException as e:
        raise SqlRejected(f"SQL parse error: {e}") from None
    return set().union(*(set(getattr(s, "named_parameters", set()) or set()) for s in stmts)) if stmts else set()


def _jsonable(v: Any) -> Any:
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        return v if math.isfinite(v) else str(v)
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, (dt.datetime, dt.date, dt.time)):
        return v.isoformat()
    if isinstance(v, dt.timedelta):
        return str(v)
    if isinstance(v, (bytes, bytearray, memoryview)):
        return base64.b64encode(bytes(v)).decode()
    if isinstance(v, uuid.UUID):
        return str(v)
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    if isinstance(v, dict):
        return {str(k): _jsonable(x) for k, x in v.items()}
    return str(v)


def _escape(v: str) -> str:
    return v.replace("'", "''")


@dataclass
class _Engine:
    access: Access
    environment: str = "prod"
    created: float = field(default_factory=time.time)
    con: duckdb.DuckDBPyConnection | None = None
    # Own credential of a user or service account (ADR-0035): "client_id:secret" and the Polaris scope.
    credential: str | None = None
    scope: str = "PRINCIPAL_ROLE:ALL"

    def open(self) -> None:
        s = get_settings()
        credential = self.credential or catalog_properties(self.access, self.environment)["credential"]
        client_id, client_secret = credential.split(":", 1)
        config: dict[str, Any] = {
            "autoinstall_known_extensions": False,
            "autoload_known_extensions": False,
            "allow_community_extensions": False,
            "memory_limit": "2GB",
            "threads": 4,
        }
        if s.duckdb_extension_dir:
            config["extension_directory"] = str(s.duckdb_extension_dir)
        con = connect(config)
        for ext in ("httpfs", "avro", "iceberg"):
            con.execute(f"LOAD {ext}")
        con.execute(
            f"""CREATE SECRET olh_polaris (
                TYPE iceberg,
                CLIENT_ID '{_escape(client_id)}',
                CLIENT_SECRET '{_escape(client_secret)}',
                OAUTH2_SERVER_URI '{_escape(s.polaris_url)}/api/catalog/v1/oauth/tokens',
                OAUTH2_SCOPE '{_escape(self.scope)}',
                EXTRA_HTTP_HEADERS MAP {{'Polaris-Realm': '{_escape(s.polaris_realm)}'}}
            )"""
        )
        con.execute(
            # The environment's catalog is always attached as "lakehouse" (ADR-0034), so the same SQL and the
            # same pipelines run unchanged in every environment.
            f"ATTACH '{_escape(s.catalog_for(self.environment))}' AS {CATALOG_ALIAS} "
            f"(TYPE iceberg, ENDPOINT '{_escape(s.polaris_url)}/api/catalog', SECRET olh_polaris)"
        )
        con.execute("SET disabled_filesystems='LocalFileSystem,HTTPFileSystem'")
        con.execute("SET lock_configuration=true")
        self.con = con

    def cursor(self) -> duckdb.DuckDBPyConnection:
        if self.con is None:
            self.open()
        assert self.con is not None
        return self.con.cursor()


class QueryService:
    """Process-wide registry of engines and running queries."""

    RECYCLE_S = 20 * 60
    # DuckDB remembers which schemas the catalog has. An answer that a table does not exist counts only when it comes
    # from an engine that is younger than this.
    FRESH_S = 3
    # Per-caller engines (ADR-0035) are kept for the most recently active callers only.
    MAX_USER_ENGINES = 16

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._engines: dict[tuple[Access, str], _Engine] = {}
        self._user_engines: dict[tuple[str, Access, str, bool], _Engine] = {}
        self._running: dict[str, duckdb.DuckDBPyConnection] = {}

    def _engine(self, access: Access, environment: str = "prod") -> _Engine:
        key = (access, environment)
        with self._lock:
            eng = self._engines.get(key)
            if eng is None or time.time() - eng.created > self.RECYCLE_S:
                eng = _Engine(access, environment)
                eng.open()
                self._engines[key] = eng
            return eng

    def _user_engine(self, p: Principal, access: Access, environment: str) -> _Engine:
        """An engine authenticated as the caller's own Polaris principal, scoped to ``access``."""
        from . import principals

        key = (p.id, access, environment, p.shares)
        with self._lock:
            eng = self._user_engines.pop(key, None)
            if eng is not None and time.time() - eng.created <= self.RECYCLE_S:
                self._user_engines[key] = eng  # re-insert: most recently used last
                return eng
        oc = principals.credential_for(p, access)
        eng = _Engine(access, environment, credential=oc.credential.credential, scope=oc.scope)
        eng.open()
        with self._lock:
            self._user_engines[key] = eng
            while len(self._user_engines) > self.MAX_USER_ENGINES:
                self._user_engines.pop(next(iter(self._user_engines)))
        return eng

    def _for(self, access: Access, environment: str, principal: Principal | None) -> _Engine:
        if principal is not None and user_principals_enabled():
            return self._user_engine(principal, access, environment)
        return self._engine(access, environment)

    def _renew(self, old: _Engine) -> bool:
        """Let go of an engine that may not know the newest schemas. Not of one that was just opened: its answer is
        right, and queries with a wrong name must not open one engine after the other."""
        with self._lock:
            for engines in (self._engines, self._user_engines):
                for key in [k for k, eng in engines.items() if eng is old]:
                    if time.time() - old.created < self.FRESH_S:
                        return False
                    del engines[key]
                    return True
        return False

    def _ask(self, ask: Callable[[_Engine], T], access: Access, environment: str, principal: Principal | None) -> T:
        """Ask an engine. When it does not know a name, ask a new one once: a pipeline may have made the table a moment
        ago. Names are looked up before anything runs, so nothing runs twice."""
        engine = self._for(access, environment, principal)
        try:
            return ask(engine)
        except duckdb.CatalogException as e:
            if "does not exist" not in str(e) or not self._renew(engine):
                raise
        return ask(self._for(access, environment, principal))

    def forget_owner(self, owner_id: str) -> None:
        with self._lock:
            for key in [k for k in self._user_engines if k[0] == owner_id]:
                del self._user_engines[key]

    def reset(self) -> None:
        with self._lock:
            self._engines.clear()
            self._user_engines.clear()

    def use(
        self,
        fn: Callable[[duckdb.DuckDBPyConnection], T],
        access: Access,
        environment: str = "prod",
        principal: Principal | None = None,
    ) -> T:
        """Call ``fn`` with a raw cursor, for trusted internal callers (pipelines, profiling). Not exposed to users."""

        def ask(engine: _Engine) -> T:
            cur = engine.cursor()
            try:
                return fn(cur)
            finally:
                cur.close()

        return self._ask(ask, access, environment, principal)

    def execute(
        self,
        sql: str,
        access: Access,
        limit: int,
        query_id: str | None = None,
        timeout_s: int | None = None,
        params: dict[str, Any] | None = None,
        environment: str = "prod",
        principal: Principal | None = None,
    ) -> QueryResult:
        """Run one guarded statement. ``params`` are bound by DuckDB to ``$name`` placeholders (prepared
        statement values, never spliced into the SQL text)."""
        stype = check_allowed(sql, access)
        qid = query_id or uuid.uuid4().hex
        limit = max(1, min(limit, get_settings().max_result_rows))
        with tracing.span(
            f"duckdb {stype}", query_id=qid, statement_type=stype, access=access, environment=environment
        ) as sp:
            sp.set_attribute("db.system.name", "duckdb")
            result = self._ask(
                lambda engine: self._execute(engine, sql, qid, stype, limit, timeout_s, params),
                access,
                environment,
                principal,
            )
            tracing.set_attrs(sp, rows=result.row_count, truncated=result.truncated)
            return result

    def _execute(
        self,
        engine: _Engine,
        sql: str,
        qid: str,
        stype: str,
        limit: int,
        timeout_s: int | None,
        params: dict[str, Any] | None,
    ) -> QueryResult:
        cur = engine.cursor()
        timer = threading.Timer(timeout_s or get_settings().query_timeout_s, cur.interrupt)
        with self._lock:
            self._running[qid] = cur
        t0 = time.perf_counter()
        timer.start()
        try:
            try:
                parts = create_as(sql) if stype == "create" else None
                if parts is not None:
                    self._create_as(cur, parts, params)
                elif params:
                    cur.execute(sql, params)
                else:
                    cur.execute(sql)
            except duckdb.InvalidInputException as e:
                if "interrupted" in str(e).lower():
                    raise TimeoutError("Query cancelled or timed out") from None
                raise
            except duckdb.InterruptException:
                raise TimeoutError("Query cancelled or timed out") from None
            desc = cur.description or []
            rows = cur.fetchmany(limit + 1) if desc else []
        finally:
            timer.cancel()
            with self._lock:
                self._running.pop(qid, None)
            cur.close()
        truncated = len(rows) > limit
        rows = rows[:limit]
        return QueryResult(
            query_id=qid,
            columns=[{"name": d[0], "type": str(d[1])} for d in desc],
            rows=[[_jsonable(v) for v in r] for r in rows],
            row_count=len(rows),
            truncated=truncated,
            elapsed_ms=int((time.perf_counter() - t0) * 1000),
            statement_type=stype,
        )

    @staticmethod
    def _create_as(cur: duckdb.DuckDBPyConnection, c: CreateAs, params: dict[str, Any] | None) -> None:
        """Create the table with the columns of the query, then fill it. Leaves the number of rows as the result."""
        args = [params] if params else []
        # The newlines keep a comment at the end of the query from hiding what follows it.
        columns = cur.execute(f"DESCRIBE (\n{c.query}\n)", *args).fetchall()
        spec = ", ".join(
            f'"{name.replace(chr(34), chr(34) * 2)}" {"VARCHAR" if t.startswith("ENUM") else _STORED_AS.get(t, t)}'
            for name, t, *_ in columns
        )
        try:
            cur.execute(f"CREATE TABLE {c.table} ({spec})")
        except duckdb.CatalogException as e:
            if c.if_not_exists and "already exists" in str(e):
                cur.execute('SELECT 0::BIGINT AS "Count"')
                return
            raise
        try:
            cur.execute(f"INSERT INTO {c.table}\n{c.query}", *args)
        except BaseException:
            # Also after a timeout: the table did not exist before, and must not stay behind empty.
            fresh = cur.cursor()
            try:
                fresh.execute(f"DROP TABLE {c.table}")
            except duckdb.Error:
                log.exception("could not drop %s after filling it failed", c.table)
            finally:
                fresh.close()
            raise

    def export_arrow(
        self, sql: str, access: Access, max_rows: int, environment: str = "prod", principal: Principal | None = None
    ):
        stype = check_allowed(sql, access)
        if stype != "select":
            raise SqlRejected("Only SELECT statements can be exported")
        limited = f"SELECT * FROM ({sql}) LIMIT {int(max_rows)}"
        return self.use(lambda cur: cur.sql(limited).to_arrow_table(), access, environment, principal)

    def cancel(self, query_id: str) -> bool:
        with self._lock:
            cur = self._running.get(query_id)
        if cur is None:
            return False
        cur.interrupt()
        return True


_service: QueryService | None = None


def query_service() -> QueryService:
    global _service
    if _service is None:
        from . import principals

        _service = QueryService()
        principals.on_forget(_service.forget_owner)
    return _service
