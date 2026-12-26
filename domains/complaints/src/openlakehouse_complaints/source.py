"""Ask the Consumer Financial Protection Bureau (CFPB) how many complaints it got: by product, company, state, problem
and answer, for one quarter at a time. No key. The data is in the public domain (CC0)."""

from __future__ import annotations

import datetime as dt
import json
from concurrent.futures import ThreadPoolExecutor
from typing import Any, NamedTuple

import httpx
from openlakehouse.pipelines.download import SourceError, client, get_text

WHAT = "the CFPB's complaints"
PARTS = ("company", "state", "issue", "timely", "company_response")
AT_ONCE = 3  # questions at the same time


class Answer(NamedTuple):
    quarter_end: dt.date
    product: str  # as the CFPB writes it, or empty: all of them
    total: int
    parts: dict[str, dict[str, int]]


def _counts(found: dict[str, Any], part: str) -> dict[str, int]:
    inner = found["aggregations"][part][part]
    if inner.get("sum_other_doc_count"):
        raise SourceError(f"{WHAT}: the list of each {part} is cut off")
    return {str(b["key"]): int(b["doc_count"]) for b in inner["buckets"]}


def ask(http: httpx.Client, url: str, start: dt.date, end: dt.date, product: str = "", wait_s: float = 1.0) -> Answer:
    """Both days are part of the question."""
    params = {"size": "0", "date_received_min": start.isoformat(), "date_received_max": end.isoformat()}
    text = get_text(http, url, params | ({"product": product} if product else {}), WHAT, wait_s)
    try:
        found = json.loads(text)
        total = found["hits"]["total"]
        if total["relation"] != "eq":
            raise SourceError(f"{WHAT}: the total is not exact")
        return Answer(
            end, product, int(total["value"]), {p: _counts(found, p) for p in (PARTS if product else ("product",))}
        )
    except (ValueError, KeyError, TypeError) as e:
        raise SourceError(f"{WHAT} have a format that this pipeline does not know: {text[:200]!r}") from e


def quarter(http: httpx.Client, url: str, start: dt.date, end: dt.date, wait_s: float = 1.0) -> list[Answer]:
    """All of them first, which names the products, and then each product."""
    whole = ask(http, url, start, end, wait_s=wait_s)
    with ThreadPoolExecutor(AT_ONCE) as pool:
        each = pool.map(lambda p: ask(http, url, start, end, p, wait_s), whole.parts["product"])
        return [whole, *each]


__all__ = ["PARTS", "Answer", "SourceError", "ask", "client", "quarter"]
