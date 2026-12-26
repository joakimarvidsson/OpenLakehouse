"""Checked answers (ADR-0113): saved queries that an engineer confirmed as the way to answer a question.

What "active customer" means is in somebody's head, not in the catalog. Once an engineer has confirmed a query for a
question, the assistant gets that query with every question that is close to it, and says so when it used it. The query
runs as the person who asks, so it shows nobody more than they may see.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

import sqlglot
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlglot import exp

from . import llm, semantic
from .db import SavedQuery, session_scope
from .lakehouse import restricted

MAX_QUESTION = 300
MAX_SQL = 6000  # longer ones would fill the prompt of a small model
MAX_CHECKED = 500
SHOWN = 2
CLOSE = 0.62  # cosine of two questions; unrelated ones about the same tables are around 0.5
SAME = 0.95  # so many shared words that the meaning needs no model
SHARED = 0.5  # share of the words, without an embedding model
STOP = set(
    "a an and any are as at be by can could did do does for from give had has have how i in is it its last many me "
    "much my of on or our per please show tell that the their there this to us was we were what when which who will "
    "with you number count list get find".split()
)


@dataclass(frozen=True)
class Checked:
    id: str
    name: str
    question: str
    sql: str
    checked_by: str


def words(text: str) -> set[str]:
    found = {w for w in re.findall(r"[^\W_]+", text.lower()) if w not in STOP}
    return {w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w for w in found}


def plain(sql: str) -> str:
    """The query without its layout and comments, to tell whether two are the same."""
    try:
        return sqlglot.parse_one(sql, read="duckdb").sql(dialect="duckdb", comments=False)
    except sqlglot.errors.SqlglotError:
        return " ".join(sql.split())


def schemas(sql: str) -> set[str]:
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
    except sqlglot.errors.SqlglotError:
        return set()
    return {t.db for t in tree.find_all(exp.Table) if t.db}


def check(p: Any, question: str, sql: str) -> str:
    """The question as it is stored. ValueError says what is wrong with it or with the query."""
    from . import drafts

    question = " ".join(question.split())
    if not words(question):
        raise ValueError("Write the question that this query answers")
    if len(question) > MAX_QUESTION:
        raise ValueError(f"The question is longer than {MAX_QUESTION} characters")
    if len(sql) > MAX_SQL:
        raise ValueError(f"The query is longer than {MAX_SQL} characters. Build a table or a metric from it instead")
    if hidden := schemas(sql) & restricted.names():
        raise ValueError(f"The assistant never reads restricted schemas: {', '.join(sorted(hidden))}")
    drafts.check_query(p, {"sql": sql}, empty_ok=True)  # it is a SELECT, and the engine can plan it
    return question


def everything(db: Session | None = None) -> list[Checked]:
    """All checked queries, without those that read a schema that has been restricted since."""
    if db is None:
        with session_scope() as own:
            return everything(own)
    q = select(SavedQuery).where(SavedQuery.question.is_not(None)).order_by(SavedQuery.name).limit(MAX_CHECKED)
    rows = [Checked(r.id, r.name, r.question or "", r.sql, r.checked_by or "") for r in db.scalars(q)]
    hidden = restricted.names() if rows else set()
    return [r for r in rows if not schemas(r.sql) & hidden]


def broken(p: Any) -> list[dict[str, str]]:
    """The checked queries that do not work any more, for example since a column was renamed. The engine plans each one
    as the person who looks; nothing is run."""
    from . import drafts

    out = []
    for c in everything():
        try:
            drafts.check_query(p, {"sql": c.sql}, empty_ok=True)
        except ValueError as e:
            out.append({"id": c.id, "question": c.question, "error": str(e)[:500]})
    return out


def close_to(question: str, known: Iterable[Checked], limit: int = SHOWN) -> list[Checked]:
    """The ones whose question is close to this one, the closest first."""
    rows, mine = list(known), words(question)
    if not rows or not mine:
        return []
    scores = {}
    for r in rows:
        other = words(r.question)
        share = 2 * len(mine & other) / (len(mine) + len(other)) if other else 0.0
        if share >= SHARED:
            scores[r.id] = share
    if max(scores.values(), default=0) >= SAME:  # no need to load another model
        return _best(rows, scores, limit)
    try:
        first, *others = semantic.vectors([question[: semantic.MAX_TEXT], *(r.question for r in rows)])
        for r, v in zip(rows, others, strict=True):
            if (near := semantic.cosine(first, v)) >= CLOSE:
                scores[r.id] = max(scores.get(r.id, 0.0), near)
    except llm.ModelUnavailable:  # no embedding model: the words have to do
        pass
    return _best(rows, scores, limit)


def _best(rows: list[Checked], scores: dict[str, float], limit: int) -> list[Checked]:
    return sorted((r for r in rows if r.id in scores), key=lambda r: -scores[r.id])[:limit]


def for_prompt(found: Iterable[Checked]) -> str:
    return "\n".join(json.dumps({"question": c.question, "sql": c.sql}, ensure_ascii=False) for c in found)


def used(steps: Iterable[dict[str, Any]], known: Iterable[Checked]) -> list[dict[str, str]]:
    """The checked queries that were run exactly as they are. One with a change is not a checked one any more."""
    ran = {plain(str(s["arguments"].get("sql") or "")) for s in steps if s["ok"] and s["tool"] == "run_sql"}
    return [
        {"id": c.id, "name": c.name, "question": c.question, "checked_by": c.checked_by}
        for c in known
        if ran and plain(c.sql) in ran
    ]
