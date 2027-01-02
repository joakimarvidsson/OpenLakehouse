"""Workspace assistant (ADR-0030): natural language to SQL, and SQL explanations, with a pluggable model.

The model sits behind an OpenAI-compatible ``/chat/completions`` endpoint (Ollama's ``/v1`` by default; vLLM,
llama.cpp server and hosted providers speak the same protocol). The assistant:

* sends only the question and the *schemas* (table and column names and types) of tables the read-only catalog
  can see, never table rows;
* treats the model's answer as untrusted: the SQL must be exactly one read-only query that passes the platform's
  SQL guard and names only tables that were in its context, or it is sent back once for repair and otherwise
  returned with ``valid: false``;
* never executes anything. The user reviews the SQL and runs it through the SQL service with their own role.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Literal

import sqlglot
from sqlglot import exp

from . import joins, llm, semantic
from .config import get_settings
from .lakehouse.query import CATALOG_ALIAS, SqlRejected, check_allowed

log = logging.getLogger(__name__)

Engine = Literal["duckdb", "trino"]
MAX_COLUMNS = 60  # per table in the prompt; wide tables are cut, and the prompt says so
_WORD = re.compile(r"[a-z0-9]+")
_STOP = {
    "the",
    "and",
    "for",
    "with",
    "from",
    "what",
    "which",
    "show",
    "give",
    "list",
    "per",
    "by",
    "of",
    "in",
    "is",
    "are",
    "was",
    "how",
    "many",
    "much",
    "each",
    "all",
    "top",
    "last",
    "me",
    "a",
    "an",
    "to",
    "on",
    "count",
    "counts",
    "row",
    "rows",
}
_LAYER_BOOST = {"gld": 0.3, "slv": 0.2, "plt": 0.1, "brz": 0.0}


NOT_CONFIGURED = "The assistant is not configured (set OLH_ASSISTANT_URL or a cloud fallback)"


class AssistantUnavailable(RuntimeError):
    """The assistant is not configured, or the model endpoint failed."""


@dataclass
class TableContext:
    namespace: str
    name: str
    columns: list[tuple[str, str]] = field(default_factory=list)

    @property
    def fqn(self) -> str:
        return f"{CATALOG_ALIAS}.{self.namespace}.{self.name}"


# ---- context ----------------------------------------------------------------------------------------------------


def _tokens(text: str) -> set[str]:
    out = set()
    for w in _WORD.findall(text.lower()):
        if w in _STOP or len(w) < 2:
            continue
        out.add(w)
        if len(w) > 3 and w.endswith("s"):
            out.add(w[:-1])  # "trades" matches "trade"
    return out


def rank_tables(
    question: str,
    tables: list[tuple[str, str]],
    pinned: list[str],
    k: int,
    columns: dict[tuple[str, str], list[tuple[str, str]]] | None = None,
) -> list[tuple[str, str]]:
    """Pick up to ``k`` (namespace, table) pairs for the prompt: pinned ones first, then by how many words of the
    question are in the name, or for less in the ``columns`` (Gold before Silver before Bronze on ties)."""
    q = _tokens(question)
    available = set(tables)
    chosen = [t for t in (tuple(x.split(".", 1)) for x in pinned) if t in available]

    def score(t: tuple[str, str]) -> tuple[float, str, str]:
        ns, name = t
        words = _tokens(name.replace("_", " ")) | _tokens(ns.replace("_", " "))
        inside = _tokens(" ".join(c for c, _ in (columns or {}).get(t, [])).replace("_", " "))
        s = len(q & words) + 0.6 * len((q & inside) - words) + _LAYER_BOOST.get(ns[:3], 0.0)
        return (-s, ns, name)

    rest = sorted((t for t in tables if t not in chosen), key=score)
    return (chosen + rest)[:k]


def list_all_tables() -> list[tuple[str, str]]:
    """Every (namespace, table) the read-only catalog lists."""
    from .lakehouse.catalog import get_catalog
    from .lakehouse.restricted import visible_tables

    cat = get_catalog("read")
    out = []
    for ns in cat.list_namespaces():
        name = ".".join(ns)
        out.extend((name, t[-1]) for t in visible_tables(cat, name))
    return out


def load_columns(namespace: str, table: str) -> list[tuple[str, str]]:
    from .lakehouse.catalog import get_catalog, remember_columns

    tbl = get_catalog("read").load_table(f"{namespace}.{table}")
    return remember_columns(namespace, table, [(f.name, str(f.field_type)) for f in tbl.schema().fields])


def gather_context(question: str, pinned: list[str], k: int) -> list[TableContext]:
    from .lakehouse.catalog import is_recent, known_columns

    took = _Phases()
    tables = list_all_tables()
    took.done("list")
    ranked = len(tables) > k  # else every table goes in, and there is nothing to rank
    known = {t: c for t in tables if (c := known_columns(*t))} if ranked else {}
    # The ones that fit by their names first, in case there is no time for all.
    unknown = rank_tables(question, [t for t in tables if t not in known], [], len(tables)) if ranked else []
    took.done("known")
    loaded = _columns_of(unknown, _PATIENCE_S)
    took.done("unknown")
    picked = rank_tables(question, tables, pinned, k, known | loaded)
    if ranked:
        picked += _joined(picked, set(tables))
    took.done("rank")
    # What the model gets is read now: columns from a few minutes ago are only good for finding the tables. All at
    # once, and before the tables that are read ahead: one after the other behind those, eleven tables took longer
    # than a person waits (ADR-0261).
    need = [t for t in dict.fromkeys(picked) if not loaded.get(t)]
    with _question_reads():
        if len(need) > 1:
            with ThreadPoolExecutor(len(need), thread_name_prefix="question") as pool:
                loaded |= dict(zip(need, pool.map(lambda t: load_columns(*t), need), strict=True))
        else:
            loaded |= {t: load_columns(*t) for t in need}
    took.done("read")
    took.tell(len(tables), len(known), len(unknown), len(need))
    if not all(is_recent(*t) for t in known):
        learn_columns()  # for the next question; what we know was good enough to find the tables for this one
    return [TableContext(ns, name, loaded[(ns, name)]) for ns, name in picked]


_SLOW_S = 2.0  # from here on, a person notices the wait before the model has even begun


class _Phases:
    """How long each step of finding the tables for a question took. A slow one is told in the log with its steps:
    the first suggestion of a release run once waited over five seconds, and nothing said where (ADR-0261)."""

    def __init__(self) -> None:
        self.start = self.last = time.monotonic()
        self.steps: dict[str, float] = {}

    def done(self, step: str) -> None:
        now = time.monotonic()
        self.steps[step], self.last = now - self.last, now

    def tell(self, tables: int, known: int, unknown: int, read: int) -> None:
        total = self.last - self.start
        steps = ", ".join(f"{name} {s:.2f} s" for name, s in self.steps.items())
        log.log(
            logging.WARNING if total >= _SLOW_S else logging.DEBUG,
            "finding the tables for a question took %.2f s (%s): %d tables, %d with known columns, %d without, %d read",
            total, steps, tables, known, unknown, read,
        )  # fmt: skip


_learning = threading.Lock()
_nobody_asks = threading.Event()  # cleared while a question reads the tables for its answer
_nobody_asks.set()
_asking, _asking_lock = [0], threading.Lock()
_GIVE_WAY_S = 20.0  # at most: a question that hangs must not stop the reading ahead for good


@contextmanager
def _question_reads() -> Iterator[None]:
    """While this is open, tables that are read ahead wait, so that the question gets the catalog first."""
    with _asking_lock:
        _asking[0] += 1
        _nobody_asks.clear()
    try:
        yield
    finally:
        with _asking_lock:
            _asking[0] -= 1
            if not _asking[0]:
                _nobody_asks.set()


_PATIENCE_S = 1.5  # how long a question waits for the columns of tables nobody opened yet


def learn_columns(new_only: bool = False) -> threading.Thread | None:
    """Read the columns of all tables in the background, so that nobody has to wait for that with a question. After a
    start, this took longer than the answer. With ``new_only``, those of tables that were not read before, as after a
    run. Does nothing while it is running already."""
    from .lakehouse.catalog import is_recent, known_columns

    if not _learning.acquire(blocking=False):
        return None

    def learn() -> None:
        try:
            there = known_columns if new_only else is_recent
            _columns_of([t for t in list_all_tables() if not there(*t)])
            semantic.learn()
        except Exception as e:  # noqa: BLE001 - a question reads them itself then
            log.warning("the columns of the tables could not be read ahead: %s", e)
        finally:
            _learning.release()

    thread = threading.Thread(target=learn, name="learn-columns", daemon=True)
    thread.start()
    return thread


def _joined(picked: list[tuple[str, str]], there: set[tuple[str, str]], limit: int = 3) -> list[tuple[str, str]]:
    """The dimensions of the picked tables that are not picked themselves, those of the best table first (ADR-0134)."""
    known = joins.known()
    out: list[tuple[str, str]] = []
    for ns, name in picked:
        for j in joins.of(f"{ns}.{name}", known):
            other = tuple(j["table"].split(".", 1))
            if j["matches"] == "one" and other in there and other not in picked and other not in out:
                out.append(other)  # type: ignore[arg-type]
    return out[:limit]


def _columns_of(
    tables: list[tuple[str, str]], timeout_s: float | None = None
) -> dict[tuple[str, str], list[tuple[str, str]]]:
    """The columns of ``tables``. After ``timeout_s``, those that were read by then; the others are read behind it."""

    def load(t: tuple[str, str]) -> list[tuple[str, str]]:
        _nobody_asks.wait(_GIVE_WAY_S)
        try:
            return load_columns(*t)
        except Exception:  # noqa: BLE001 - one unreadable table must not stop the answer
            return []

    pool = ThreadPoolExecutor(8, thread_name_prefix="columns")
    reading = {pool.submit(load, t): t for t in tables}
    pool.shutdown(wait=False)
    return {reading[f]: f.result() for f in wait(reading, timeout=timeout_s).done}


# ---- prompts ----------------------------------------------------------------------------------------------------


def _schema_block(tables: list[TableContext]) -> str:
    lines = []
    for t in tables:
        cols = ", ".join(f"{c} {ty}" for c, ty in t.columns[:MAX_COLUMNS])
        more = f", ... ({len(t.columns) - MAX_COLUMNS} more columns)" if len(t.columns) > MAX_COLUMNS else ""
        lines.append(f"- {t.fqn}({cols}{more})")
    fit = joins.between({f"{t.namespace}.{t.name}" for t in tables})
    if fit:
        lines.append("\nHow they join:")
        a = CATALOG_ALIAS
        lines += [f"- {a}.{j.table}.{j.column} = {a}.{j.to}.{j.to_column}" for j in fit]
    near = [(t, note) for t in tables if (note := joins.places([c for c, _ in t.columns]))]
    if near:
        lines.append(f"\nIn {' and '.join(t.fqn for t, _ in near)}: {near[0][1]}")
    return "\n".join(lines) or "(no tables are visible)"


def sql_messages(question: str, tables: list[TableContext], engine: Engine) -> list[dict[str, str]]:
    dialect = "DuckDB" if engine == "duckdb" else "Trino"
    system = (
        f"You write one {dialect} SQL query for an Apache Iceberg lakehouse. Rules:\n"
        "1. Exactly one read-only statement: SELECT or WITH ... SELECT. Never INSERT, UPDATE, DELETE, CREATE, "
        "DROP, ATTACH, COPY, SET or PRAGMA.\n"
        f"2. Only use the tables listed below, always fully qualified as {CATALOG_ALIAS}.<namespace>.<table>, "
        "and only their listed columns.\n"
        "3. Add a LIMIT of at most 1000 unless the query aggregates to a few rows.\n"
        '4. Reply with JSON only: {"sql": "<query>", "explanation": "<one or two sentences>"}. If the tables '
        'cannot answer the question, reply {"sql": "", "explanation": "<what is missing>"}.\n\n'
        f"Tables:\n{_schema_block(tables)}"
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": question}]


def explain_messages(sql: str, tables: list[TableContext]) -> list[dict[str, str]]:
    system = (
        "Explain what this SQL query returns, for a data analyst, in at most five short sentences of plain "
        "language. Mention filters, joins and aggregations, and anything surprising. Do not rewrite the query.\n\n"
        f"Tables it may use:\n{_schema_block(tables)}"
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": sql}]


# ---- model ------------------------------------------------------------------------------------------------------


def configured() -> bool:
    return llm.configured()


def complete(messages: list[dict[str, str]]) -> llm.Completion:
    """One chat completion from the provider chain (local first, then opted-in cloud fallbacks)."""
    try:
        return llm.complete(messages)
    except llm.ModelUnavailable as e:
        raise AssistantUnavailable(str(e)) from None


def chat(messages: list[dict[str, str]]) -> str:
    """One non-streaming chat completion; returns the assistant message text."""
    return complete(messages).text


# ---- parsing and validation -------------------------------------------------------------------------------------


def parse_reply(text: str) -> tuple[str, str]:
    """(sql, explanation) from a model reply: the JSON object we asked for, else a fenced SQL block, else the text."""
    text = text.strip()
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()  # reasoning models
    fenced_json = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    candidates = [fenced_json.group(1)] if fenced_json else []
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start : end + 1])
    for c in candidates:
        try:
            obj = json.loads(c)
        except ValueError:
            continue
        if isinstance(obj, dict) and "sql" in obj:
            return str(obj.get("sql") or "").strip(), str(obj.get("explanation") or "").strip()
    fenced = re.search(r"```(?:sql)?\s*(.*?)```", text, re.S | re.I)
    if fenced:
        rest = (text[: fenced.start()] + text[fenced.end() :]).strip()
        return fenced.group(1).strip(), rest
    return text, ""


def referenced_tables(sql: str, engine: Engine) -> set[str]:
    """Fully qualified tables a query reads (CTE names excluded); raises SqlRejected on a parse error."""
    try:
        trees = sqlglot.parse(sql, read=engine)
    except sqlglot.errors.ParseError as e:
        raise SqlRejected(f"SQL parse error: {str(e)[:300]}") from None
    out = set()
    for tree in trees:
        if tree is None:
            continue
        ctes = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
        for t in tree.find_all(exp.Table):
            if not t.catalog and not t.db and t.name.lower() in ctes:
                continue
            name = ".".join(p for p in (t.catalog, t.db, t.name) if p).lower()
            out.add(name or t.sql(dialect=engine)[:80])  # a table function such as read_csv(...)
    return out


def validate(sql: str, engine: Engine, allowed: set[str]) -> str | None:
    """None when ``sql`` is one read-only query over ``allowed`` tables; otherwise the reason it is not."""
    if not sql:
        return "The model did not return a query"
    try:
        trees = [t for t in sqlglot.parse(sql, read=engine) if t is not None]
        if len(trees) != 1:
            return "Submit one statement at a time"
        if not isinstance(trees[0], exp.Query):
            return "Only SELECT queries are suggested"
        if engine == "duckdb":
            check_allowed(sql, "read")  # the same guard the SQL service applies before running anything
        tables = referenced_tables(sql, engine)
    except SqlRejected as e:
        return str(e)
    except sqlglot.errors.ParseError as e:
        return f"SQL parse error: {str(e)[:300]}"
    unknown = sorted(t for t in tables if t not in allowed)
    if unknown:
        return f"Unknown or unqualified tables: {', '.join(unknown)} (use {CATALOG_ALIAS}.<namespace>.<table>)"
    if not tables:
        return "The query reads no lakehouse table"
    return None


# ---- entry points -----------------------------------------------------------------------------------------------


def generate_sql(question: str, pinned: list[str], engine: Engine = "duckdb") -> dict[str, Any]:
    """Suggest SQL for ``question``. One repair round when the first answer fails validation."""
    s = get_settings()
    if not configured():
        raise AssistantUnavailable(NOT_CONFIGURED)
    tables = gather_context(question, pinned, s.assistant_max_tables)
    allowed = {t.fqn.lower() for t in tables}
    messages = sql_messages(question, tables, engine)
    attempts = 0
    while True:
        attempts += 1
        done = complete(messages)
        reply = done.text
        sql, explanation = parse_reply(reply)
        sql = sql.strip().rstrip(";").strip()
        if sql:
            error = validate(sql, engine, allowed)
        else:  # the model says the tables cannot answer the question, which is a valid answer when it says why
            error = None if explanation else "The model did not return a query"
        if error is None or attempts >= 2:
            break
        messages = [
            *messages,
            {"role": "assistant", "content": reply},
            {"role": "user", "content": f"That query was rejected: {error}. Reply with corrected JSON only."},
        ]
    return {
        "sql": sql,
        "explanation": explanation,
        "valid": bool(sql) and error is None,
        "error": error,
        "tables": [t.fqn for t in tables],
        "engine": engine,
        "model": done.model,
        "provider": done.provider,
        "attempts": attempts,
    }


def explain_sql(sql: str, engine: Engine = "duckdb") -> dict[str, Any]:
    s = get_settings()
    if not configured():
        raise AssistantUnavailable(NOT_CONFIGURED)
    try:
        names = referenced_tables(sql, engine)
    except SqlRejected:
        names = set()
    known = {f"{CATALOG_ALIAS}.{ns}.{t}".lower(): (ns, t) for ns, t in list_all_tables()}
    tables = [TableContext(ns, t, load_columns(ns, t)) for key, (ns, t) in sorted(known.items()) if key in names]
    done = complete(explain_messages(sql, tables[: s.assistant_max_tables]))
    text = re.sub(r"<think>.*?</think>", "", done.text, flags=re.S).strip()
    return {"explanation": text, "model": done.model, "provider": done.provider}
