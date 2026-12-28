"""Download the American Community Survey from the US Census Bureau: public domain, without a key.

Each autumn there is an edition about one year, with every area of 65,000 people or more, and each winter one about five
years together, with every county. An edition has a file for each table, a file with the names of the areas, and one
that says what each column means. The columns are found by that meaning: in 2025 the ones about schooling moved."""

from __future__ import annotations

import csv
import re
import time
from collections.abc import Iterator
from typing import NamedTuple

import httpx
import pyarrow as pa
from openlakehouse.pipelines.download import SourceError, ask, client, listing

FIRST_YEAR = 2021  # older editions have another format
WHO = "the US Census Bureau"
AREAS = {"010": "usa", "040": "state", "050": "county", "160": "city", "310": "metro"}
WANTED = {1: ("010", "040", "050", "160", "310"), 5: ("010", "040", "050")}


class Part(NamedTuple):
    """Columns of a table that are added up."""

    table: str
    label: str  # pattern of what the column means
    indent: int | None = None  # how deep it stands in the table; some words are there again for each age
    columns: int = 1


PARTS: dict[str, Part] = {
    "population": Part("B01003", "Total"),
    "median_age": Part("B01002", "Total:"),
    "income": Part("B19013", "Median household income in the past 12 months.*"),
    "gini": Part("B19083", "Gini Index"),
    "poverty_known": Part("B17001", "Total:"),
    "poor": Part("B17001", "Income in the past 12 months below poverty level:"),
    "adults": Part("B23025", "Total:"),
    "in_labor_force": Part("B23025", "In labor force:"),
    "civilian_labor_force": Part("B23025", "Civilian labor force:"),
    "unemployed": Part("B23025", "Unemployed"),
    "rent": Part("B25064", "Median gross rent"),
    "rent_share": Part("B25071", "Median gross rent as a percentage of household income"),
    "tenants": Part("B25070", "Total:"),
    "tenants_unknown": Part("B25070", "Not computed"),
    "tenants_30_pct": Part("B25070", "(30.0 to 34.9|35.0 to 39.9|40.0 to 49.9|50.0) percent.*", None, 4),
    "tenants_50_pct": Part("B25070", "50.0 percent or more"),
    "home_value": Part("B25077", r"Median value \(dollars\)"),
    "households": Part("B25003", "Total:"),
    "renting": Part("B25003", "Renter occupied"),
    "homes": Part("B25002", "Total:"),
    "empty_homes": Part("B25002", "Vacant"),
    "people_per_home": Part("B25010", "Total:"),
    "lives_alone": Part("B11001", "Householder living alone"),
    "aged_25": Part("B15003", "Total:"),
    "degree": Part("B15003", "(Bachelor's|Master's|Professional school|Doctorate) degree", None, 4),
    "diploma": Part("B15003", "Regular high school diploma|GED or .*|Some college, .*|Associate's degree", None, 5),
    "workers": Part("B08301", "Total:"),
    "drove_alone": Part("B08301", "Drove alone"),
    "public_transport": Part("B08301", "Public transportation.*"),
    "walked": Part("B08301", "Walked"),
    "from_home": Part("B08301", "Worked from home"),
    "travel_minutes": Part("B08013", r"Aggregate travel time to work \(in minutes\):"),
    "insurance_known": Part("B27010", "Total:"),
    "uninsured": Part("B27010", "No health insurance coverage", None, 4),
    "birthplace_known": Part("B05002", "Total:"),
    "born_abroad": Part("B05002", "Foreign.born:"),
    "aged_5": Part("B06007", "Total:"),
    "only_english": Part("B06007", "Speak only English", 1),
    "internet_known": Part("B28002", "Total:"),
    "no_internet": Part("B28002", "No Internet access"),
    "cars_known": Part("B08201", "Total:"),
    "no_car": Part("B08201", "No vehicle available", 1),
    "aged_18": Part("B21001", "Total:"),
    "veterans": Part("B21001", "Veteran", 1),
}
# The edition about one year has these in a shorter form too, which it gives for many more areas.
SHORTER = {"B06007", "B08301", "B15003", "B17001", "B27010"}
SCHEMA = pa.schema([(name, pa.string()) for name in ("area", "place", "name", "part", "label", "estimate", "margin")])


class Edition(NamedTuple):
    year: int  # the last one
    years: int  # 1 or 5
    version: str  # when the Bureau wrote its files

    @property
    def name(self) -> str:
        return f"{self.year}-{self.years}"

    @property
    def folder(self) -> str:
        return f"{self.year}/table-based-SF"

    def table(self, part: str) -> str:
        table = PARTS[part].table
        return f"C{table[1:]}" if self.years == 1 and table in SHORTER else table

    @property
    def tables(self) -> list[str]:
        return sorted({self.table(part) for part in PARTS})

    def file(self, table: str) -> str:
        return f"acsdt{self.years}y{self.year}-{table.lower()}.dat"


def editions(http: httpx.Client, url: str, first_year: int, wait_s: float = 1.0) -> list[Edition]:
    """The editions that are complete. A new one is put there little by little."""
    found = []
    years = sorted(int(n) for n in listing(http, url, WHO, wait_s) if re.fullmatch(r"20\d\d", n))
    for year in [y for y in years if y >= first_year]:
        folders = listing(http, f"{url}/{year}/table-based-SF/data", WHO, wait_s)
        for n in (1, 5):
            if f"{n}YRData" not in folders:
                continue
            files = listing(http, f"{url}/{year}/table-based-SF/data/{n}YRData", WHO, wait_s)
            edition = Edition(year, n, "")
            needed = [edition.file(t) for t in edition.tables]
            if all(f in files for f in needed):
                found.append(edition._replace(version=max(files[f] for f in needed)))
    for n in (1, 5):
        if not any(e.years == n for e in found):
            raise SourceError(f"{WHO} has no edition of {n} years of the survey since {first_year} any more")
    return found


def _lines(http: httpx.Client, url: str, last: str) -> Iterator[str]:
    """The lines of a file until the areas of the kind ``last`` are over. A file has the areas from large to small, and
    the small ones are most of it."""
    with http.stream("GET", url) as r:
        if r.status_code != 200:
            raise SourceError(f"{WHO} did not send {url.rsplit('/', 1)[-1]}: HTTP {r.status_code}")
        for i, line in enumerate(r.iter_lines()):
            place = re.search(r"(?:^|\|)(\d{3})\w{4}US", line)
            if i and place and place[1] > last:
                return
            yield line.removeprefix("\ufeff")


def _table(http: httpx.Client, url: str, last: str, wait_s: float) -> list[dict[str, str]]:
    """A file as rows. A connection that breaks is tried once more."""
    for attempt in (1, 2, 3):
        try:
            return list(csv.DictReader(_lines(http, url, last), delimiter="|", quoting=csv.QUOTE_NONE))
        except httpx.TransportError as e:
            if attempt == 3:
                raise SourceError(f"{WHO} did not send {url.rsplit('/', 1)[-1]}: {type(e).__name__}") from e
            time.sleep(wait_s * 2**attempt)
    raise AssertionError


def columns(http: httpx.Client, url: str, e: Edition, wait_s: float = 1.0) -> dict[str, list[tuple[str, str]]]:
    """The columns of each part in this edition, and what they mean."""
    path = f"{url}/{e.folder}/documentation/ACS{e.year}{e.years}YR_Table_Shells.txt"
    text = ask(http, path, WHO, wait_s).content.decode("utf-8-sig")
    lines: dict[str, list[dict[str, str]]] = {}
    for line in csv.DictReader(text.splitlines(), delimiter="|", quoting=csv.QUOTE_NONE):
        if line["Unique ID"]:
            lines.setdefault(line["Table ID"], []).append(line)
    found = {}
    for name, part in PARTS.items():
        its = [
            line
            for line in lines.get(e.table(name), [])
            if re.fullmatch(part.label, line["Label"].strip()) and part.indent in (None, int(line["Indent"]))
        ]
        if len(its) != part.columns:
            raise SourceError(
                f"Table {e.table(name)} of {e.year} has {len(its)} columns of '{part.label}' instead of {part.columns}"
            )
        found[name] = [(line["Unique ID"], line["Label"].strip()) for line in its]
    return found


def load(http: httpx.Client, url: str, e: Edition, wait_s: float = 1.0) -> pa.Table:
    """The needed columns of an edition as text, one row for each area and column."""
    wanted = WANTED[e.years]
    names = {
        r["GEO_ID"]: (AREAS[r["SUMLEVEL"]], r["NAME"].strip())
        for r in _table(http, f"{url}/{e.folder}/documentation/Geos{e.year}{e.years}YR.txt", wanted[-1], wait_s)
        if r["SUMLEVEL"] in wanted and r["COMPONENT"] == "00"
    }
    meant = columns(http, url, e, wait_s)
    rows: dict[str, list[str | None]] = {name: [] for name in SCHEMA.names}
    for table in e.tables:
        its = [(p, *c) for p, found in meant.items() if e.table(p) == table for c in found]
        there = set()
        for r in _table(http, f"{url}/{e.folder}/data/{e.years}YRData/{e.file(table)}", wanted[-1], wait_s):
            if (geo := r["GEO_ID"]) not in names:
                continue
            there.add(geo)
            area, name = names[geo]
            for part, column, label in its:
                before, _, number = column.rpartition("_")
                try:
                    cells = r[f"{before}_E{number}"], r[f"{before}_M{number}"]
                except KeyError as k:
                    raise SourceError(f"The file {e.file(table)} of {WHO} has no column {k}") from None
                row = (area, geo.split("US", 1)[1], name, part, label, *cells)
                for column_name, value in zip(rows, row, strict=True):
                    rows[column_name].append(value)
        if len(there) < 0.9 * len(names):
            raise SourceError(f"The file {e.file(table)} of {WHO} has {len(there)} of {len(names)} areas")
    return pa.table(rows, SCHEMA)


__all__ = ["FIRST_YEAR", "PARTS", "Edition", "SourceError", "client", "columns", "editions", "load"]
