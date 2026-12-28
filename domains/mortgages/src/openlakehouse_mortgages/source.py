"""Ask the HMDA Data Browser how many mortgages there were: by year, state, lender and group of applicants.

US lenders have to report every application for a mortgage under the Home Mortgage Disclosure Act, and the Consumer
Financial Protection Bureau publishes them. The files have 100 columns for each of 12 million applications a year. The
service counts them, by what the lender did and one more thing at a time, without a key."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator

import httpx
from openlakehouse.pipelines.download import SourceError, ask

from .names import ACTIONS, BY_PURPOSE, FIRST_YEAR, LENDERS, SPLITS, STATES

WHO = "the mortgage service of the CFPB"
COLUMNS = ("year", "state", "lei", "split", "part", "action", "loans", "amount")
Row = tuple[int, str | None, str | None, str, str, str, int, float]


def _counts(
    http: httpx.Client, url: str, wait_s: float, year: int, split: str, state: str | None = None, lei: str | None = None
) -> list[Row] | None:
    """The numbers of one year, or None when the service does not have the year."""
    where = {k: v for k, v in (("states", state), ("leis", lei)) if v}
    params = {"years": str(year), "actions_taken": ACTIONS, split: ",".join(SPLITS[split].groups), **where}
    path = "aggregations" if where else "nationwide/aggregations"
    r = ask(http, f"{url}/{path}", WHO, wait_s, (200, 400), params=params)
    if r.status_code == 400:
        if "years in the range" in r.text:
            return None
        raise SourceError(f"{WHO} refused the question for {year}: {r.text[:300]}")
    try:
        found = r.json()["aggregations"]
        rows = [
            (year, state, lei, split, x[split], x["actions_taken"], int(x["count"]), float(x["sum"])) for x in found
        ]
    except (ValueError, KeyError, TypeError) as e:
        raise SourceError(f"{WHO} answers in another form than before: {e}") from e
    if new := {r[4] for r in rows} - set(SPLITS[split].groups):
        raise SourceError(f"{WHO} has unknown values of {split}: {', '.join(sorted(new))}")
    return rows


def years(http: httpx.Client, url: str, today: dt.date, wait_s: float = 1.0) -> dict[int, list[Row]]:
    """The years that the service has, each with the numbers of the country by purpose. One question for each year says
    whether anything changed: lenders correct their reports for three years."""
    out = {}
    for year in range(FIRST_YEAR, today.year + 1):
        rows = _counts(http, url, wait_s, year, BY_PURPOSE)
        if rows:
            out[year] = rows
    if not out:
        raise SourceError(f"{WHO} has no year since {FIRST_YEAR}")
    return out


def read_year(http: httpx.Client, url: str, year: int, wait_s: float = 1.0) -> Iterator[Row]:
    """Everything else of a year: the country and each state by each split, and the largest lenders by purpose."""
    for split in SPLITS:
        for state in (None, *STATES):
            if state or split != BY_PURPOSE:
                yield from _counts(http, url, wait_s, year, split, state) or []


def lenders(http: httpx.Client, url: str, year: int, wait_s: float = 1.0) -> list[tuple[int, str, str, int]]:
    """Year, identifier, name and records of each lender, the largest first."""
    r = ask(http, f"{url}/filers", WHO, wait_s, params={"years": str(year)})
    try:
        found = [(year, x["lei"], " ".join(x["name"].split()), int(x["count"])) for x in r.json()["institutions"]]
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise SourceError(f"{WHO} lists the lenders in another form than before: {e}") from e
    if not found:
        raise SourceError(f"{WHO} has no lenders for {year}")
    return sorted(found, key=lambda x: (-x[3], x[1]))


def read_lenders(
    http: httpx.Client, url: str, found: list[tuple[int, str, str, int]], wait_s: float = 1.0
) -> Iterator[Row]:
    for year, lei, _, _ in found[:LENDERS]:
        yield from _counts(http, url, wait_s, year, BY_PURPOSE, lei=lei) or []
