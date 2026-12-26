"""AI-drafted data tests for SQL models (ADR-0048).

The model sees the SQL model's query, its description, the columns it outputs (when the query names them) and the
schemas of the lakehouse tables it reads: metadata only, never rows. Every suggestion is validated with the same
parser that checks saved models (``transform.DataTest.parse``), checked against the output columns, and
de-duplicated against the tests the model already has; anything else is returned as rejected, with the reason.
Nothing is saved: the suggestions go into the editor, and an engineer saves the model as usual.
"""

from __future__ import annotations

import json
import re
from typing import Any

import sqlglot
from sqlglot import exp

from . import assistant, llm
from . import transform as tf
from .config import get_settings

MAX_SUGGESTIONS = 20


class SuggestFailed(RuntimeError):
    """The model answered, but not with a list of tests."""


def _plain_sql(sql: str) -> str:
    """The query with ``{{ ref('x') }}`` as a bare table name and Jinja blocks removed, so it parses."""
    sql = tf.REF_RE.sub(lambda m: f"ref_{m.group(1) or m.group(2)}", sql)
    sql = re.sub(r"\{%.*?%\}", "", sql, flags=re.S)
    return re.sub(r"\{\{.*?\}\}", "this_model", sql, flags=re.S)


def output_columns(sql: str) -> list[str] | None:
    """Column names the query outputs, or None when they cannot be known (``*``, parse error)."""
    try:
        tree = sqlglot.parse_one(_plain_sql(sql), read="duckdb")
    except sqlglot.errors.ParseError:
        return None
    select = tree if isinstance(tree, exp.Select) else tree.find(exp.Select)
    if select is None:
        return None
    names = []
    for e in select.expressions:
        if isinstance(e, exp.Star) or (isinstance(e, exp.Column) and isinstance(e.this, exp.Star)):
            return None
        name = e.alias_or_name
        if not name:
            return None
        names.append(name)
    return names


def context_tables(sql: str) -> list[assistant.TableContext]:
    try:
        names = assistant.referenced_tables(_plain_sql(sql), "duckdb")
    except Exception:  # noqa: BLE001 - context is best effort; the suggestion is still validated
        return []
    known = {f"lakehouse.{ns}.{t}".lower(): (ns, t) for ns, t in assistant.list_all_tables()}
    picked = [known[n] for n in sorted(names) if n in known][: get_settings().assistant_max_tables]
    return [assistant.TableContext(ns, t, assistant.load_columns(ns, t)) for ns, t in picked]


def messages(
    sql: str, description: str, columns: list[str] | None, tables: list[assistant.TableContext]
) -> list[dict[str, str]]:
    system = (
        "You write data tests for a SQL model in a lakehouse. The tests run on the model's result after each build. "
        "Test types (JSON objects):\n"
        '- {"type": "not_null", "column": "<c>"}\n'
        '- {"type": "unique", "column": "<c>"}\n'
        '- {"type": "accepted_values", "column": "<c>", "values": [...]}  only when the SQL fixes the values\n'
        '- {"type": "min_rows", "min_rows": <n>}\n'
        '- {"type": "expression", "expression": "<DuckDB boolean expression over output columns>"}  e.g. '
        '"price >= 0"\n'
        'Add "warn_only": true for tests that should warn rather than fail the build.\n'
        "Suggest the few tests that catch real breakage: keys unique and not null, required fields not null, "
        "values in their natural range, at least one row. Use only the output columns. Do not invent values.\n"
        'Reply with JSON only: {"tests": [ ... ]}'
    )
    cols = ", ".join(columns) if columns else "(not known: the query selects *)"
    schemas = "\n".join(f"- {t.fqn}({', '.join(f'{c} {ty}' for c, ty in t.columns[:60])})" for t in tables)
    user = (
        f"Description: {description or '(none)'}\n"
        f"Output columns: {cols}\n"
        f"Tables it reads:\n{schemas or '(none known)'}\n\n"
        f"SQL:\n{sql}"
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def parse(text: str, key: str = "tests") -> list[Any]:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    candidates = [fenced.group(1)] if fenced else []
    for open_, close in (("{", "}"), ("[", "]")):
        start, end = text.find(open_), text.rfind(close)
        if start != -1 and end > start:
            candidates.append(text[start : end + 1])
    for c in candidates:
        try:
            obj = json.loads(c)
        except ValueError:
            continue
        if isinstance(obj, dict) and isinstance(obj.get(key), list):
            return obj[key]
        if isinstance(obj, list):
            return obj
    raise SuggestFailed(f"The model did not return a list of {key}; try again or write them yourself")


def suggest(sql: str, description: str, existing: list[dict[str, Any]]) -> dict[str, Any]:
    """Draft tests for a model. Raises ``llm.ModelUnavailable`` or ``SuggestFailed``."""
    columns = output_columns(sql)
    done = llm.complete(messages(sql, description, columns, context_tables(sql)))
    seen = set()
    for raw in existing:
        try:
            seen.add(json.dumps(tf.DataTest.parse(raw).as_dict(), sort_keys=True))
        except tf.ModelError:
            continue
    tests, rejected = [], []
    for raw in parse(done.text)[: MAX_SUGGESTIONS * 2]:
        try:
            test = tf.DataTest.parse(raw)
        except tf.ModelError as e:
            rejected.append({"test": raw, "reason": str(e)})
            continue
        if columns is not None and test.column is not None and test.column not in columns:
            rejected.append({"test": raw, "reason": f"{test.column!r} is not an output column"})
            continue
        key = json.dumps(test.as_dict(), sort_keys=True)
        if key in seen:
            continue
        seen.add(key)
        tests.append(test.as_dict())
    return {
        "tests": tests[:MAX_SUGGESTIONS],
        "rejected": rejected[:MAX_SUGGESTIONS],
        "output_columns": columns,
        "model": done.model,
        "provider": done.provider,
        "writes": False,
    }
