"""AI-drafted metrics for a table (ADR-0096), as data tests are drafted (ADR-0048).

The model sees the table's name, its columns with their types and descriptions, and the metrics there are: metadata
only, never rows. Every suggestion goes through the check that a saved metric does, against the table as it is.
Nothing is saved: a suggestion fills in the form, and an engineer creates the metric as usual.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pydantic import ValidationError

from . import llm, suggest_tests
from .metric_defs import MetricIn

MAX_SUGGESTIONS = 8

SYSTEM = """You define business metrics on one table of a lakehouse. A metric is one number that people ask for again
and again, such as revenue or active customers. It is an SQL aggregate over the rows of the table.
Each metric is a JSON object:
{"name": "<lowercase_with_underscores>", "description": "<what it means, in the words people use>",
 "expression": "<DuckDB aggregate over the columns, e.g. sum(amount) or count(DISTINCT customer_id)>",
 "filter": "<SQL condition for the rows that count, or empty>", "time_column": "<date or timestamp column, or null>",
 "dimensions": ["<column to split by: a category, status, place or name>"], "unit": "<unit when known, or empty>"}
Suggest 3 to 5 metrics that matter for what the table is about. Every column in an expression goes inside an aggregate.
Do not add up prices, rates, ratios or ids: use avg, min or max for those. Use only the columns given. Give each metric
the columns that people would split it by. Use a filter only when the column descriptions say which values there are.
Reply with JSON only: {"metrics": [ ... ]}"""


def messages(table: str, comment: str, columns: list[dict[str, str]], existing: list[MetricIn]) -> list[dict[str, str]]:
    lines = [f"- {c['name']} {c['type']}{': ' + c['doc'] if c['doc'] else ''}" for c in columns[:100]]
    known = [f"- {m.name}: {m.expression}{f' where {m.filter}' if m.filter else ''}" for m in existing]
    user = (
        f"Table: {table}\nDescription: {comment or '(none)'}\nColumns:\n"
        + "\n".join(lines)
        + "\n\nMetrics there are already (do not repeat them):\n"
        + ("\n".join(known) or "(none)")
    )
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]


def _draft(raw: Any, table: str, columns: dict[str, dict[str, str]]) -> MetricIn:
    """A metric from what the model wrote. Split columns that are not there are left out; the rest has to be right."""
    if not isinstance(raw, dict):
        raise ValueError("not a metric")
    dims = raw.get("dimensions") if isinstance(raw.get("dimensions"), list) else []
    time = str(raw.get("time_column") or "").lower()
    is_time = time in columns and columns[time]["type"].startswith(("date", "timestamp"))
    return MetricIn(
        name=str(raw.get("name") or ""),
        description=str(raw.get("description") or "")[:1000],
        table=table,
        expression=str(raw.get("expression") or ""),
        filter=str(raw.get("filter") or ""),
        time_column=time if is_time else None,
        dimensions=[d for d in map(str, dims) if d.lower() in columns and d.lower() != time],
        unit=str(raw.get("unit") or "")[:32],
    )


def suggest(
    table: str,
    comment: str,
    columns: list[dict[str, str]],
    existing: list[MetricIn],
    check: Callable[[MetricIn], MetricIn],
) -> dict[str, Any]:
    """Draft metrics. ``check`` raises ValueError for one that does not work. Raises ``llm.ModelUnavailable`` or
    ``suggest_tests.SuggestFailed``."""
    here = [m for m in existing if m.table == table]
    done = llm.complete(messages(table, comment, columns, here))
    by_name = {c["name"].lower(): c for c in columns}
    names, same = {m.name for m in existing}, {(m.expression, m.filter) for m in here}
    metrics: list[dict[str, Any]] = []
    rejected: list[dict[str, str]] = []
    for raw in suggest_tests.parse(done.text, "metrics")[: MAX_SUGGESTIONS * 2]:
        try:
            m = check(_draft(raw, table, by_name))
        except ValidationError as e:
            first = e.errors()[0]
            reason = f"{'.'.join(str(x) for x in first['loc'])}: {first['msg']}"
        except ValueError as e:
            reason = str(e)
        else:
            if m.name not in names and (m.expression, m.filter) not in same:
                names.add(m.name)
                same.add((m.expression, m.filter))
                metrics.append(m.model_dump())
            continue
        rejected.append({"name": str(raw.get("name") if isinstance(raw, dict) else raw)[:63], "reason": reason[:300]})
    return {
        "metrics": metrics[:MAX_SUGGESTIONS],
        "rejected": rejected[:MAX_SUGGESTIONS],
        "model": done.model,
        "provider": done.provider,
        "writes": False,
    }
