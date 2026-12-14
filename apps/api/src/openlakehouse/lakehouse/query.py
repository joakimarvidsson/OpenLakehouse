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
from dataclasses import dataclass, field
from typing import Any

import duckdb

from ..config import get_settings
from .catalog import Access, catalog_properties

log = logging.getLogger(__name__)

CATALOG_ALIAS = "lakehouse"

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


def check_allowed(sql: str, access: Access) -> str:
    types = classify(sql)
    if len(types) != 1:
        raise SqlRejected("Submit one statement at a time")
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

    def open(self) -> None:
        s = get_settings()
        props = catalog_properties(self.access, self.environment)
        client_id, client_secret = props["credential"].split(":", 1)
        config: dict[str, Any] = {
            "autoinstall_known_extensions": False,
            "autoload_known_extensions": False,
            "allow_community_extensions": False,
            "memory_limit": "2GB",
            "threads": 4,
        }
        if s.duckdb_extension_dir:
            config["extension_directory"] = str(s.duckdb_extension_dir)
        con = duckdb.connect(":memory:", config=config)
        for ext in ("httpfs", "avro", "iceberg"):
            con.execute(f"LOAD {ext}")
        con.execute(
            f"""CREATE SECRET olh_polaris (
                TYPE iceberg,
                CLIENT_ID '{_escape(client_id)}',
                CLIENT_SECRET '{_escape(client_secret)}',
                OAUTH2_SERVER_URI '{_escape(s.polaris_url)}/api/catalog/v1/oauth/tokens',
                OAUTH2_SCOPE 'PRINCIPAL_ROLE:ALL',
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

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._engines: dict[tuple[Access, str], _Engine] = {}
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

    def reset(self) -> None:
        with self._lock:
            self._engines.clear()

    def cursor(self, access: Access, environment: str = "prod") -> duckdb.DuckDBPyConnection:
        """A raw cursor for trusted internal callers (pipelines). Not exposed to users."""
        return self._engine(access, environment).cursor()

    def execute(
        self,
        sql: str,
        access: Access,
        limit: int,
        query_id: str | None = None,
        timeout_s: int | None = None,
        params: dict[str, Any] | None = None,
        environment: str = "prod",
    ) -> QueryResult:
        """Run one guarded statement. ``params`` are bound by DuckDB to ``$name`` placeholders (prepared
        statement values, never spliced into the SQL text)."""
        stype = check_allowed(sql, access)
        qid = query_id or uuid.uuid4().hex
        limit = max(1, min(limit, get_settings().max_result_rows))
        cur = self._engine(access, environment).cursor()
        timer = threading.Timer(timeout_s or get_settings().query_timeout_s, cur.interrupt)
        with self._lock:
            self._running[qid] = cur
        t0 = time.perf_counter()
        timer.start()
        try:
            try:
                if params:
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

    def export_arrow(self, sql: str, access: Access, max_rows: int, environment: str = "prod"):
        stype = check_allowed(sql, access)
        if stype != "select":
            raise SqlRejected("Only SELECT statements can be exported")
        cur = self._engine(access, environment).cursor()
        try:
            return cur.execute(f"SELECT * FROM ({sql}) LIMIT {int(max_rows)}").to_arrow_table()
        finally:
            cur.close()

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
        _service = QueryService()
    return _service
