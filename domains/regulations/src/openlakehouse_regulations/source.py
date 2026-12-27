"""Ask the Federal Register, the daily journal of the US government, for what it published. Anybody may reproduce it
without restriction (1 CFR 2.6), and its interface needs no key.

One question answers with at most 2,000 documents, so rules are asked for by month, and what a president signed by
year."""

from __future__ import annotations

import datetime as dt
import json
from typing import Any, NamedTuple

import httpx
from openlakehouse.pipelines.download import SourceError, ask, client

WHO = "the Federal Register"
FIRST_YEAR = 1994  # The interface has nothing before.
PER_PAGE, MOST = 1000, 2000
FIELDS = (
    "document_number citation type subtype title abstract action agencies publication_date effective_on "
    "comments_close_on signing_date significant president executive_order_number page_length html_url correction_of "
    "regulation_id_numbers topics"
).split()
RULES, PRESIDENTIAL = ("RULE", "PRORULE"), ("PRESDOCU",)
COUNTED = {"RULE": "rule", "PRORULE": "proposed_rule", "NOTICE": "notice", "PRESDOCU": "presidential"}


class Part(NamedTuple):
    """Documents that are asked for together."""

    name: str
    types: tuple[str, ...]
    first: dt.date
    last: dt.date


def parts(first_year: int, today: dt.date) -> list[Part]:
    """What presidents signed by year since the beginning, and rules by month since ``first_year``."""
    out = [
        Part(f"presidential {y}", PRESIDENTIAL, dt.date(y, 1, 1), dt.date(y, 12, 31))
        for y in range(FIRST_YEAR, today.year + 1)
    ]
    for y in range(first_year, today.year + 1):
        for m in range(1, 13 if y < today.year else today.month + 1):
            last = dt.date(y + m // 12, m % 12 + 1, 1) - dt.timedelta(days=1)
            out.append(Part(f"rules {y}-{m:02d}", RULES, dt.date(y, m, 1), last))
    return out


def _json(r: httpx.Response, what: str, kind: type) -> Any:
    try:
        found = r.json()
    except ValueError as e:
        raise SourceError(f"{what} of {WHO} is no JSON: {r.text[:200]}") from e
    if not isinstance(found, kind):
        raise SourceError(f"{what} of {WHO} has another format: {r.text[:200]}")
    return found


def documents(http: httpx.Client, url: str, part: Part, wait_s: float = 1.0) -> list[dict[str, Any]]:
    """All documents of a part. Fewer than the source counts is an error."""
    question: list[tuple[str, str | int]] = [
        ("per_page", PER_PAGE),
        ("order", "oldest"),
        ("conditions[publication_date][gte]", part.first.isoformat()),
        ("conditions[publication_date][lte]", part.last.isoformat()),
        *(("conditions[type][]", t) for t in part.types),
        *(("fields[]", f) for f in FIELDS),
    ]
    out: list[dict[str, Any]] = []
    page, count = 1, None
    while count is None or len(out) < count:
        r = ask(http, f"{url}/documents.json", WHO, wait_s, params=[*question, ("page", page)])
        found = _json(r, f"The list {part.name}", dict)
        count, rows = found.get("count"), found.get("results") or []
        if not isinstance(count, int) or (rows and set(FIELDS) - set(rows[0])):
            raise SourceError(f"The list {part.name} of {WHO} has another format: {json.dumps(found)[:200]}")
        if count > MOST:
            raise SourceError(f"{WHO} has {count} documents in {part.name}, and gives at most {MOST} of them")
        out += rows
        if not rows and len(out) < count:
            raise SourceError(f"{WHO} counts {count} documents in {part.name}, and gave {len(out)}")
        page += 1
    return out


def agencies(http: httpx.Client, url: str, wait_s: float = 1.0) -> list[dict[str, Any]]:
    found = _json(ask(http, f"{url}/agencies.json", WHO, wait_s), "The list of agencies", list)
    if not found or {"id", "name", "parent_id"} - set(found[0]):
        raise SourceError(f"The list of agencies of {WHO} has another format")
    return found


def counts(http: httpx.Client, url: str, kind: str, wait_s: float = 1.0) -> dict[str, int]:
    """How many documents of a type were published in each month since 1994."""
    r = ask(http, f"{url}/documents/facets/monthly", WHO, wait_s, params={"conditions[type][]": kind})
    found = _json(r, f"The number of documents of the type {kind}", dict)
    try:
        return {dt.date.fromisoformat(month).isoformat(): int(of["count"]) for month, of in found.items()}
    except (ValueError, KeyError, TypeError) as e:
        raise SourceError(f"The number of documents of {WHO} has another format: {r.text[:200]}") from e


__all__ = ["COUNTED", "FIRST_YEAR", "Part", "SourceError", "agencies", "client", "counts", "documents", "parts"]
