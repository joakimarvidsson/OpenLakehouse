"""Download the figures of US counties: income and output from the Bureau of Economic Analysis (BEA), people from the
Census Bureau and house prices from the Federal Housing Finance Agency (FHFA). No key, all in the public domain.

Every file has its own layout. Here they become one: a row for each place, measure and year, with the value as text as
it was delivered."""

from __future__ import annotations

import csv
import hashlib
import io
import re
import zipfile
from collections.abc import Iterator
from typing import NamedTuple

import httpx
import openpyxl
import pyarrow as pa
from openlakehouse.pipelines.download import SourceError, ask, client

COLUMNS = ("place_code", "place_name", "state_name", "measure", "year", "value")
# Lines of the BEA's tables -> our name of the measure
TABLES = {
    "CAINC1": {"1": "income_thousand_usd", "2": "population", "3": "income_per_person_usd"},
    "CAGDP1": {"1": "real_gdp_thousand_usd", "3": "gdp_thousand_usd"},
}
# Columns of the Census Bureau, each followed by the year -> our name
PEOPLE = {
    "POPESTIMATE": "census_population",
    "BIRTHS": "births",
    "DEATHS": "deaths",
    "INTERNATIONALMIG": "moved_from_abroad",
    "DOMESTICMIG": "moved_within_usa",
}
PRICES = ("State", "County", "FIPS code", "Year", "Annual Change (%)", "HPI")
PRICE_FILE = "hpi_at_county.xlsx"

Row = tuple[str, str, str, str, str, str]


class Edition(NamedTuple):
    digest: str  # of the file, so that the same one is not stored twice
    rows: pa.Table


def _edition(body: bytes, rows: Iterator[Row], what: str) -> Edition:
    columns = list(zip(*rows, strict=True))
    if not columns:
        raise SourceError(f"{what} has no rows")
    data = {name: pa.array(values, pa.string()) for name, values in zip(COLUMNS, columns, strict=True)}
    return Edition(hashlib.sha256(body).hexdigest(), pa.table(data))


def _bea_rows(body: bytes, table: str, what: str) -> Iterator[Row]:
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as z:
            name = next(n for n in z.namelist() if re.fullmatch(rf"{table}__ALL_AREAS_\d+_\d+\.csv", n))
            lines = csv.reader(io.StringIO(z.read(name).decode("latin-1")))
    except (zipfile.BadZipFile, StopIteration) as e:
        raise SourceError(f"{what} has another format: no list of all areas") from e
    header = next(lines, [])
    years = [(i, y) for i, y in enumerate(header) if re.fullmatch(r"\d{4}", y)]
    if header[:2] != ["GeoFIPS", "GeoName"] or "LineCode" not in header or not years:
        raise SourceError(f"{what} has another format: {header[:9]}")
    line_code, measures = header.index("LineCode"), TABLES[table]
    for r in lines:
        # Notes follow the rows, with one field
        if len(r) == len(header) and r[line_code].strip() in measures:
            for i, year in years:
                yield r[0].strip(' "'), r[1].strip(), "", measures[r[line_code].strip()], year, r[i].strip()


def fetch_bea(http: httpx.Client, url: str, table: str, wait_s: float = 1.0) -> Edition:
    what = f"the table {table} of the BEA"
    body = ask(http, f"{url}/{table}.zip", what, wait_s, follow_redirects=True).content
    return _edition(body, _bea_rows(body, table, what), what)


def _people_rows(body: bytes, what: str) -> Iterator[Row]:
    lines = csv.DictReader(io.StringIO(body.decode("latin-1")))
    header = lines.fieldnames or []
    wanted = [(c, PEOPLE[m[1]], m[2]) for c in header if (m := re.fullmatch(r"([A-Z]+)(\d{4})", c)) and m[1] in PEOPLE]
    if not {"STATE", "COUNTY", "STNAME", "CTYNAME"} <= set(header) or len({m for _, m, _ in wanted}) < len(PEOPLE):
        raise SourceError(f"{what} has another format: {list(header)[:9]}")
    for r in lines:
        for column, measure, year in wanted:
            yield r["STATE"] + r["COUNTY"], r["CTYNAME"], r["STNAME"], measure, year, r[column]


def fetch_people(http: httpx.Client, url: str, this_year: int, wait_s: float = 1.0) -> Edition:
    """The newest list of the Census Bureau. That of a year comes out in the spring after it."""
    what = "the list of people by county of the Census Bureau"
    for year in range(this_year, this_year - 3, -1):
        decade = (year - 1) // 10 * 10  # the lists of 2021 to 2030 start with the census of 2020
        path = f"{decade}-{year}/counties/totals/co-est{year}-alldata.csv"
        r = ask(http, f"{url}/{path}", what, wait_s, (200, 404), follow_redirects=True)
        if r.status_code == 200:
            return _edition(r.content, _people_rows(r.content, what), what)
    raise SourceError(f"{what} is not there for {this_year - 2} to {this_year}")


def _price_rows(body: bytes, what: str) -> Iterator[Row]:
    try:
        book = openpyxl.load_workbook(io.BytesIO(body), read_only=True, data_only=True)
        lines = book.worksheets[0].iter_rows(values_only=True)
        if not any(tuple(r[: len(PRICES)]) == PRICES for r in lines):
            raise SourceError(f"{what} has another format: no row with {', '.join(PRICES)}")
    except (zipfile.BadZipFile, KeyError, IndexError, OSError) as e:
        raise SourceError(f"{what} is not a workbook") from e
    for line in lines:
        # A row without prices can end early
        state, county, code, year, _, index = (*line, *[None] * len(PRICES))[: len(PRICES)]
        if code is not None:
            # The code is a number in some rows, and has lost its first zero there
            value = "" if index is None else str(index)
            yield str(code).zfill(5), str(county), str(state), "house_price_index", str(year), value


def fetch_prices(http: httpx.Client, url: str, wait_s: float = 1.0) -> Edition:
    what = "the file of house prices by county of the FHFA"
    body = ask(http, f"{url}/{PRICE_FILE}", what, wait_s, follow_redirects=True).content
    return _edition(body, _price_rows(body, what), what)


__all__ = ["COLUMNS", "TABLES", "Edition", "SourceError", "client", "fetch_bea", "fetch_people", "fetch_prices"]
