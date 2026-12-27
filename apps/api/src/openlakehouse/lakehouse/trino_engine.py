"""SQL execution on Trino (full profile, ADR-0018).

Trino has two Iceberg catalogs on the same Polaris catalog:

* ``lakehouse``    – authenticated to Polaris as ``olh_trino_reader`` (read-only principal);
* ``lakehouse_rw`` – authenticated as ``olh_trino_writer``.

The API connects as one of two Trino service users: ``olh_ro`` (analysts; Trino's file-based access
control only lets it read ``lakehouse``) or ``olh_rw`` (engineers and admins). Polaris stays the
enforcement point for writes: even if a write reached ``lakehouse``, the reader principal's commit is
rejected by the catalog.

The guard below mirrors the DuckDB rules (``query.check_allowed``): one statement, an allow-list of
statement kinds, writes only for write access and only into the lakehouse catalog, no other catalogs
(``system``), no session/transaction/procedure statements, no table functions. For engineers the SQL
is written against ``lakehouse.<schema>.<table>`` exactly as in DuckDB and is routed to
``lakehouse_rw`` by rewriting the catalog name; ``lakehouse_rw`` may also be named explicitly.
"""

from __future__ import annotations

import re
import threading
import time
import uuid
from typing import Any
from urllib.parse import urlparse

import sqlglot
import trino
from sqlglot import exp
from sqlglot.dialects.dialect import Dialect
from sqlglot.errors import ParseError, TokenError
from sqlglot.tokens import TokenType

from ..config import get_settings
from .catalog import Access
from .engines import trino_cert_path
from .query import QueryResult, SqlRejected, _jsonable

CATALOG = "lakehouse"
CATALOG_RW = "lakehouse_rw"
USERS: dict[Access, str] = {"read": "olh_ro", "write": "olh_rw"}

_DIALECT = Dialect.get_or_raise("trino")
_IDENT = {TokenType.VAR, TokenType.IDENTIFIER}
_LEADING_COMMENTS = re.compile(r"^(\s*--[^\n]*(\n|$)|\s*/\*.*?\*/)*\s*", re.S)
_SHOW = re.compile(r"^show\s+(catalogs|schemas|tables|columns|stats|functions|create\s+(table|schema))\b", re.I)
_EXPLAIN = re.compile(r"^explain\b(\s+analyze\b)?(\s+verbose\b)?\s*(\((?:[^()]|\([^()]*\))*\))?\s*", re.I)
_READ_NODES = (exp.Query, exp.Describe)
_WRITES: dict[type[exp.Expression], str] = {
    exp.Insert: "insert",
    exp.Create: "create",
    exp.Delete: "delete",
    exp.Update: "update",
    exp.Merge: "merge",
    exp.Drop: "drop",
    exp.Alter: "alter",
}
_OBJECT_KINDS: dict[str, set[str]] = {"create": {"TABLE", "SCHEMA"}, "drop": {"TABLE", "SCHEMA"}, "alter": {"TABLE"}}
READ_STATEMENT_TYPES = {"select", "explain", "describe", "show"}


class TrinoFailure(RuntimeError):
    """A query Trino (or the catalog behind it) rejected. ``denied`` → HTTP 403."""

    def __init__(self, message: str, denied: bool = False) -> None:
        super().__init__(message)
        self.denied = denied


def _strip(sql: str) -> str:
    body = _LEADING_COMMENTS.sub("", sql, count=1)
    return body.strip().rstrip(";").strip()


def _tokens(sql: str):
    try:
        return _DIALECT.tokenize(sql)
    except TokenError as e:
        raise SqlRejected(f"SQL parse error: {e}") from None


def _check_tokens(sql: str, access: Access) -> None:
    """Catalog names are checked on tokens too, so statements sqlglot only parses as commands
    (SHOW …) and qualified function calls cannot reach other catalogs."""
    show = re.match(r"^show\b", sql, re.I) is not None
    # The tokenizer keeps the rest of a SHOW statement as one string; tokenize that part on its own.
    toks = _tokens(sql[4:] if show else sql)
    for i, t in enumerate(toks):
        if t.token_type not in _IDENT:
            continue
        name = t.text.lower()
        chain_start = i == 0 or toks[i - 1].token_type != TokenType.DOT
        dotted = i + 1 < len(toks) and toks[i + 1].token_type == TokenType.DOT
        if name == "system" and chain_start and (dotted or show):
            raise SqlRejected("The 'system' catalog is not permitted through the SQL service")
        if name == CATALOG_RW and access != "write":
            raise SqlRejected(f"The '{CATALOG_RW}' catalog requires the engineer role (read-only access)")


def _target(tree: exp.Expression) -> exp.Table | None:
    node = tree.this if isinstance(tree.this, exp.Expression) else None
    if isinstance(node, exp.Schema):
        node = node.this
    if isinstance(node, exp.Table):
        return node
    tables = tree.args.get("tables")  # DROP
    if tables:
        return tables[0]
    return tree.find(exp.Table)


def _check_tree(tree: exp.Expression, access: Access) -> str:
    allowed = {CATALOG, CATALOG_RW} if access == "write" else {CATALOG}
    for t in tree.find_all(exp.Table):
        if t.this is not None and not isinstance(t.this, exp.Identifier):
            raise SqlRejected("Table functions are not permitted through the SQL service")
        cat = t.catalog.lower()
        if cat and cat not in allowed:
            if cat == CATALOG_RW:
                raise SqlRejected(f"The '{CATALOG_RW}' catalog requires the engineer role (read-only access)")
            raise SqlRejected(f"Catalog '{t.catalog}' is not permitted; use the '{CATALOG}' catalog")
    if isinstance(tree, _READ_NODES):
        return "describe" if isinstance(tree, exp.Describe) else "select"
    kind = next((name for cls, name in _WRITES.items() if isinstance(tree, cls)), None)
    if kind is None:
        raise SqlRejected(f"{type(tree).__name__.upper()} statements are not permitted through the SQL service")
    obj = str(tree.args.get("kind") or "").upper()
    if kind in _OBJECT_KINDS and obj not in _OBJECT_KINDS[kind]:
        raise SqlRejected(f"{kind.upper()} {obj or 'statement'} is not permitted through the SQL service")
    if access != "write":
        raise SqlRejected(f"{kind.upper()} statements require the engineer role (read-only access)")
    target = _target(tree)
    if target is None or target.catalog.lower() not in allowed:
        raise SqlRejected(
            f"Write statements must target a table in the '{CATALOG}' catalog ({CATALOG}.<schema>.<table>)"
        )
    if kind == "create" and any(isinstance(p, exp.LocationProperty) for p in tree.find_all(exp.LocationProperty)):
        raise SqlRejected("Table locations are assigned by the catalog; the 'location' property is not permitted")
    return kind


def check_trino(sql: str, access: Access) -> tuple[str, str]:
    """Validate ``sql`` for ``access``. Returns ``(statement_type, sql_to_execute)``."""
    body = _strip(sql)
    if not body:
        raise SqlRejected("Empty SQL")
    _check_tokens(body, access)
    m = _EXPLAIN.match(body)
    if m and len(body) > m.end():
        check_trino(body[m.end() :], access)
        return "explain", _route(body, access)
    if _SHOW.match(body):
        return "show", _route(body, access)
    try:
        trees = [t for t in sqlglot.parse(body, read="trino") if t is not None]
    except (ParseError, TokenError) as e:
        raise SqlRejected(f"SQL parse error: {str(e)[:300]}") from None
    if not trees:
        raise SqlRejected("Empty SQL")
    if len(trees) != 1:
        raise SqlRejected("Submit one statement at a time")
    tree = trees[0]
    if isinstance(tree, exp.Command):
        word = (tree.name or str(tree.this) or "this").split()[0].upper()
        raise SqlRejected(f"{word} statements are not permitted through the SQL service")
    return _check_tree(tree, access), _route(body, access)


def bind_parameters(sql: str, params: dict[str, Any]) -> tuple[str, list[Any]]:
    """Turn ``$name`` placeholders (outside string literals and quoted identifiers) into positional ``?``
    parameters for a Trino prepared statement. Returns the rewritten SQL and the values in order."""
    toks = _tokens(sql)
    out, values, last = [], [], 0
    for t in toks:
        if t.token_type == TokenType.VAR and t.text.startswith("$") and len(t.text) > 1:
            name = t.text[1:]
            if name not in params:
                raise SqlRejected(f"Unknown parameter ${name}")
            out.append(sql[last : t.start])
            out.append("?")
            values.append(params[name])
            last = t.end + 1
    out.append(sql[last:])
    return "".join(out), values


def trino_parameters(sql: str) -> set[str]:
    return {t.text[1:] for t in _tokens(sql) if t.token_type == TokenType.VAR and t.text.startswith("$")}


def _functions(sql: str) -> str:
    """Trino has our ``distance_km`` under another name, with the same arguments (ADR-0185)."""
    toks = _tokens(sql)
    out, last = [], 0
    for t, after in zip(toks, toks[1:], strict=False):
        if t.token_type == TokenType.VAR and t.text.lower() == "distance_km" and after.token_type == TokenType.L_PAREN:
            out += [sql[last : t.start], "great_circle_distance"]
            last = t.end + 1
    return "".join([*out, sql[last:]])


def _route(sql: str, access: Access) -> str:
    """For write access, point ``lakehouse.`` references at the writer catalog (token positions, so
    the rest of the statement is sent byte for byte)."""
    sql = _functions(sql)
    if access != "write":
        return sql
    toks = _tokens(sql)
    out, last = [], 0
    for i, t in enumerate(toks):
        if (
            t.token_type in _IDENT
            and t.text.lower() == CATALOG
            and (i == 0 or toks[i - 1].token_type != TokenType.DOT)
            and i + 1 < len(toks)
            and toks[i + 1].token_type == TokenType.DOT
        ):
            out.append(sql[last : t.start])
            out.append(f'"{CATALOG_RW}"' if t.token_type == TokenType.IDENTIFIER else CATALOG_RW)
            last = t.end + 1
    out.append(sql[last:])
    return "".join(out)


_DENIED_MARKERS = ("forbidden", "not authorized", "access denied", "notauthorized", "permission")


class TrinoService:
    """Runs guarded statements on Trino and tracks them for cancellation."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running: dict[str, trino.dbapi.Cursor] = {}

    @staticmethod
    def configured() -> bool:
        s = get_settings()
        return bool(s.trino_url and s.trino_ro_password and s.trino_rw_password)

    def _connect(self, access: Access, timeout_s: int, username: str | None) -> trino.dbapi.Connection:
        s = get_settings()
        if not self.configured():
            raise TrinoFailure("Trino is not configured in this deployment")
        u = urlparse(s.trino_url or "")
        secret = s.trino_rw_password if access == "write" else s.trino_ro_password
        assert secret is not None
        user = USERS[access]
        tags = ["openlakehouse"] + ([f"olh_user:{username}"[:100]] if username else [])
        https = (u.scheme or "https") == "https"
        cert = trino_cert_path(s)
        return trino.dbapi.connect(
            host=u.hostname or "trino",
            port=u.port or (8443 if https else 8080),
            http_scheme="https" if https else "http",
            # Trino's self-signed certificate rendered by this API (ADR-0018); system CAs otherwise.
            verify=str(cert) if https and cert.exists() else True,
            user=user,
            auth=trino.auth.BasicAuthentication(user, secret.get_secret_value()),
            catalog=CATALOG_RW if access == "write" else CATALOG,
            source="openlakehouse-api",
            client_tags=tags,
            session_properties={"query_max_run_time": f"{int(timeout_s)}s"},
            request_timeout=timeout_s + 30,
            max_attempts=1,
        )

    def execute(
        self,
        sql: str,
        access: Access,
        limit: int,
        query_id: str | None = None,
        timeout_s: int | None = None,
        username: str | None = None,
        params: dict[str, Any] | None = None,
    ) -> QueryResult:
        stype, routed = check_trino(sql, access)
        values: list[Any] = []
        if params is not None:
            routed, values = bind_parameters(routed, params)
        s = get_settings()
        qid = query_id or uuid.uuid4().hex
        limit = max(1, min(limit, s.max_result_rows))
        timeout = int(timeout_s or s.query_timeout_s)
        conn = self._connect(access, timeout, username)
        cur = conn.cursor()
        timer = threading.Timer(timeout, self._cancel_cursor, args=(cur,))
        with self._lock:
            self._running[qid] = cur
        t0 = time.perf_counter()
        timer.start()
        try:
            if values:
                cur.execute(routed, values)
            else:
                cur.execute(routed)
            desc = cur.description or []
            rows = cur.fetchmany(limit + 1) if desc else []
            if len(rows) > limit:
                self._cancel_cursor(cur)  # stop producing rows nobody will read
        except trino.exceptions.TrinoQueryError as e:
            name = (e.error_name or "").upper()
            msg = f"{e.error_name}: {e.message}" if e.error_name else str(e.message)
            if name in ("USER_CANCELED", "EXCEEDED_TIME_LIMIT", "ADMINISTRATIVELY_KILLED"):
                raise TimeoutError("Query cancelled or timed out") from None
            denied = name == "PERMISSION_DENIED" or any(m in msg.lower() for m in _DENIED_MARKERS)
            raise TrinoFailure(msg[:2000], denied=denied) from None
        except trino.exceptions.TrinoAuthError as e:
            raise TrinoFailure(f"Trino rejected the service credentials: {e}"[:500]) from None
        except trino.exceptions.OperationalError as e:
            raise TrinoFailure(f"Trino is unreachable: {e}"[:500]) from None
        finally:
            timer.cancel()
            with self._lock:
                self._running.pop(qid, None)
            conn.close()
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
            engine="trino",
        )

    @staticmethod
    def _cancel_cursor(cur: Any) -> None:
        try:
            cur.cancel()
        except Exception:  # noqa: BLE001,S110 — best effort; the query may already be finished
            pass

    def cancel(self, query_id: str) -> bool:
        with self._lock:
            cur = self._running.get(query_id)
        if cur is None:
            return False
        self._cancel_cursor(cur)
        return True

    def running(self, query_id: str) -> bool:
        with self._lock:
            return query_id in self._running


_service: TrinoService | None = None


def trino_service() -> TrinoService:
    global _service
    if _service is None:
        _service = TrinoService()
    return _service
