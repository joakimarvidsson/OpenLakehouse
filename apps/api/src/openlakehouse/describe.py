"""AI-drafted table documentation (ADR-0046).

The model sees what the catalog already says about a table: its namespace and name, column names, types and any
existing descriptions, the table comment, and the names of the tables it is built from. Never rows or column
statistics, so a cloud fallback receives no data. The reply is a draft: nothing is written until a data engineer
reviews it and saves it through ``PUT /api/catalog/tables/{ns}/{table}/docs``.
"""

from __future__ import annotations

import json
import re
from typing import Any

from . import llm

MAX_COLUMNS = 200
MAX_DOC = 500
MAX_COMMENT = 1000


class DescribeFailed(RuntimeError):
    """The model answered, but not with usable descriptions."""


def columns_of(tbl: Any) -> list[dict[str, Any]]:
    return [{"name": f.name, "type": str(f.field_type), "doc": f.doc or ""} for f in tbl.schema().fields]


def messages(
    namespace: str, table: str, columns: list[dict[str, Any]], comment: str, upstream: list[str]
) -> list[dict[str, str]]:
    cols = "\n".join(
        f"- {c['name']} {c['type']}" + (f" -- current: {c['doc']}" if c["doc"] else "") for c in columns[:MAX_COLUMNS]
    )
    more = f"\n({len(columns) - MAX_COLUMNS} more columns not shown)" if len(columns) > MAX_COLUMNS else ""
    system = (
        "You document tables in a data lakehouse for analysts. Namespaces start with their medallion layer: brz "
        "(raw), slv (cleaned), gld (business-ready), plt (platform), sbx (sandbox).\n"
        "Write a one or two sentence description of the table, and a short description (under 20 words) of "
        "every column: what it holds and its unit or format when the name or type implies one. Keep a current "
        "description when it is already good. Do not invent facts the names do not support; say what a column "
        "most likely holds.\n"
        'Reply with JSON only: {"table": "<description>", "columns": {"<column>": "<description>", ...}}'
    )
    user = (
        f"Table: {namespace}.{table}\n"
        f"Current table description: {comment or '(none)'}\n"
        f"Built from: {', '.join(upstream) if upstream else '(unknown)'}\n"
        f"Columns:\n{cols}{more}"
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def _clean(text: Any, limit: int) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()[:limit]


def parse(text: str, names: list[str]) -> tuple[str, dict[str, str]]:
    """(table description, {column: description}) from a reply. Unknown column names are dropped, matching is
    case-insensitive, and every text is cut to its storage limit."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    candidates = [fenced.group(1)] if fenced else []
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start : end + 1])
    for c in candidates:
        try:
            obj = json.loads(c)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        cols = obj.get("columns") if isinstance(obj.get("columns"), dict) else {}
        by_lower = {n.lower(): n for n in names}
        out = {}
        for k, v in cols.items():
            name = by_lower.get(str(k).lower())
            doc = _clean(v, MAX_DOC)
            if name and doc:
                out[name] = doc
        comment = _clean(obj.get("table") or obj.get("description"), MAX_COMMENT)
        if comment or out:
            return comment, out
    raise DescribeFailed("The model did not return descriptions; try again or write them yourself")


def suggest(namespace: str, table: str, tbl: Any, upstream: list[str]) -> dict[str, Any]:
    """Draft descriptions for a loaded Iceberg table. Raises ``llm.ModelUnavailable`` or ``DescribeFailed``."""
    columns = columns_of(tbl)
    comment = tbl.metadata.properties.get("comment", "")
    done = llm.complete(messages(namespace, table, columns, comment, upstream))
    new_comment, docs = parse(done.text, [c["name"] for c in columns])
    return {
        "table": f"{namespace}.{table}",
        "comment": {"current": comment, "suggested": new_comment},
        "columns": [
            {"name": c["name"], "type": c["type"], "current": c["doc"], "suggested": docs.get(c["name"], "")}
            for c in columns
        ],
        "model": done.model,
        "provider": done.provider,
        "writes": False,
    }
