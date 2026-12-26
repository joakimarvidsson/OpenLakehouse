"""Ask USAspending.gov, the US Treasury's site on public spending, for sums of contracts: by month, agency, industry,
place and company. It needs no key.

The numbers that Dun & Bradstreet gave to companies until 2022 (DUNS) are its property, so they are dropped here, and
companies are only asked for since the government keeps its own register."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from typing import Any

import httpx
from openlakehouse.pipelines.download import SourceError, ask, client

WHAT = "USAspending.gov"
CONTRACTS = ["A", "B", "C", "D"]  # orders and contracts, without grants, loans and frame agreements
PAGE = 100
# How many pages of the largest ones. 0: all
PAGES = {"agency": 0, "country": 0, "industry": 2, "company": 3}
CATEGORY = {"agency": "awarding_agency", "country": "country", "industry": "naics", "company": "recipient"}
FIRST_YEAR = 2008  # the site answers for later years only
COMPANIES_SINCE = 2023  # the first whole fiscal year with the government's own register of companies
Row = dict[str, str | None]


def fiscal_year(day: dt.date) -> int:
    """It starts in October of the calendar year before."""
    return day.year + (day.month >= 10)


def _question(year: int, **more: Any) -> dict[str, Any]:
    period = [{"start_date": f"{year - 1}-10-01", "end_date": f"{year}-09-30"}]
    return {"filters": {"time_period": period, "award_type_codes": CONTRACTS}, **more}


class Site:
    def __init__(self, url: str, transport: httpx.BaseTransport | None = None, wait_s: float = 1.0) -> None:
        self.url, self.wait_s, self.http = url.rstrip("/"), wait_s, client(transport)

    def __enter__(self) -> Site:
        return self

    def __exit__(self, *_: object) -> None:
        self.http.close()

    def _ask(self, path: str, question: dict[str, Any]) -> dict[str, Any]:
        try:
            out = ask(self.http, f"{self.url}/search/{path}/", WHAT, self.wait_s, question=question).json()
        except ValueError:
            out = None
        if not isinstance(out, dict) or not isinstance(out.get("results"), list):
            raise SourceError(f"{WHAT} answered in a format that this pipeline does not know")
        return out

    def year(self, year: int) -> Iterator[Row]:
        """Every row of one fiscal year, as text."""
        try:
            for r in self._ask("spending_over_time", _question(year, group="month"))["results"]:
                when = r["time_period"]
                if when["fiscal_year"] == str(year):
                    yield _row("month", when["month"], None, r["aggregated_amount"])
            places = _question(year, scope="place_of_performance", geo_layer="state")
            for r in self._ask("spending_by_geography", places)["results"]:
                yield _row("state", r["shape_code"], r["display_name"], r["aggregated_amount"], r["population"])
            for dataset, category in CATEGORY.items():
                if dataset != "company" or year >= COMPANIES_SINCE:
                    yield from self._category(dataset, category, year)
        except (KeyError, TypeError, AttributeError) as e:
            raise SourceError(f"{WHAT} answered in a format that this pipeline does not know") from e

    def _category(self, dataset: str, category: str, year: int) -> Iterator[Row]:
        page, more = 1, True
        while more and (not PAGES[dataset] or page <= PAGES[dataset]):
            out = self._ask(f"spending_by_category/{category}", _question(year, limit=PAGE, page=page))
            for r in out["results"]:
                yield _row(dataset, r["uei"] if dataset == "company" else r["code"], r["name"], r["amount"])
            page, more = page + 1, bool(out["page_metadata"]["hasNext"])


def _row(dataset: str, code: Any, name: Any, amount: Any, population: Any = None) -> Row:
    values = {"dataset": dataset, "code": code, "name": name, "amount": amount, "population": population}
    return {k: None if v is None or v == "" else str(v) for k, v in values.items()}


__all__ = ["CATEGORY", "COMPANIES_SINCE", "FIRST_YEAR", "PAGES", "Row", "Site", "SourceError", "fiscal_year"]
