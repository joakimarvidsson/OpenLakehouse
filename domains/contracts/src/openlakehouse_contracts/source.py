"""Ask USAspending.gov, the US Treasury's site on public spending, for sums of contracts or grants: by month, agency,
place and who gets them. It needs no key.

The numbers that Dun & Bradstreet gave to companies until 2022 (DUNS) are its property, so they are dropped here, and
companies are only asked for since the government keeps its own register."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import httpx
from openlakehouse.pipelines.download import SourceError, ask, client

WHAT = "USAspending.gov"
FIRST_YEAR = 2008  # the site answers for later years only
COMPANIES_SINCE = 2023  # the first whole fiscal year with the government's own register of companies
PAGE = 100
Row = dict[str, str | None]


def fiscal_year(day: dt.date) -> int:
    """It starts in October of the calendar year before."""
    return day.year + (day.month >= 10)


@dataclass(frozen=True)
class Kind:
    """What to ask for: the types of award, and the lists of the largest ones."""

    awards: tuple[str, ...]
    # Name of the rows: (category of the site, how many pages of 100 of the largest ones; 0 is all)
    lists: dict[str, tuple[str, int]]
    # Rows that have the government's number of who gets the money
    registered: str
    # Name of more sums by state: the number of the one programme that they are for
    programs: dict[str, str] = field(default_factory=dict)


CONTRACTS = Kind(
    awards=("A", "B", "C", "D"),  # orders and contracts, without frame agreements
    lists={
        "agency": ("awarding_agency", 0),
        "country": ("country", 0),
        "industry": ("naics", 2),
        "company": ("recipient", 3),
    },
    registered="company",
)
GRANTS = Kind(
    awards=("02", "03", "04", "05"),  # by formula, by project, and cooperative agreements, without loans
    lists={
        "agency": ("awarding_agency", 0),
        "country": ("country", 0),
        "program": ("cfda", 5),
        "recipient": ("recipient", 3),
    },
    registered="recipient",
    programs={"medicaid": "93.778"},
)


class Site:
    def __init__(self, url: str, kind: Kind, transport: httpx.BaseTransport | None = None, wait_s: float = 1.0) -> None:
        self.url, self.kind, self.wait_s, self.http = url.rstrip("/"), kind, wait_s, client(transport)

    def __enter__(self) -> Site:
        return self

    def __exit__(self, *_: object) -> None:
        self.http.close()

    def _question(self, year: int, program: str | None = None, **more: Any) -> dict[str, Any]:
        period = [{"start_date": f"{year - 1}-10-01", "end_date": f"{year}-09-30"}]
        filters: dict[str, Any] = {"time_period": period, "award_type_codes": list(self.kind.awards)}
        if program:
            filters["program_numbers"] = [program]
        return {"filters": filters, **more}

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
            for r in self._ask("spending_over_time", self._question(year, group="month"))["results"]:
                when = r["time_period"]
                if when["fiscal_year"] == str(year):
                    yield _row("month", when["month"], None, r["aggregated_amount"])
            for dataset, program in {"state": None, **self.kind.programs}.items():
                places = self._question(year, program, scope="place_of_performance", geo_layer="state")
                for r in self._ask("spending_by_geography", places)["results"]:
                    yield _row(dataset, r["shape_code"], r["display_name"], r["aggregated_amount"], r["population"])
            for dataset, (category, pages) in self.kind.lists.items():
                if dataset != self.kind.registered or year >= COMPANIES_SINCE:
                    yield from self._list(dataset, category, pages, year)
        except (KeyError, TypeError, AttributeError) as e:
            raise SourceError(f"{WHAT} answered in a format that this pipeline does not know") from e

    def _list(self, dataset: str, category: str, pages: int, year: int) -> Iterator[Row]:
        page, more = 1, True
        while more and (not pages or page <= pages):
            out = self._ask(f"spending_by_category/{category}", self._question(year, limit=PAGE, page=page))
            for r in out["results"]:
                yield _row(dataset, r["uei"] if dataset == self.kind.registered else r["code"], r["name"], r["amount"])
            page, more = page + 1, bool(out["page_metadata"]["hasNext"])


def _row(dataset: str, code: Any, name: Any, amount: Any, population: Any = None) -> Row:
    values = {"dataset": dataset, "code": code, "name": name, "amount": amount, "population": population}
    return {k: None if v is None or v == "" else str(v) for k, v in values.items()}


__all__ = ["COMPANIES_SINCE", "CONTRACTS", "FIRST_YEAR", "GRANTS", "Kind", "Row", "Site", "SourceError", "fiscal_year"]
