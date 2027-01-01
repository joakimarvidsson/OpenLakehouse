"""Download who moved where in the USA, and what people earn in each county, from the statistics that the Internal
Revenue Service (IRS) makes of the tax returns: free to copy, without a key.

A move is a tax return with another address than the one of the year before. For each year there are five files about
moves and one about incomes. A year comes about two years after its end, all files on one day."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import NamedTuple

import duckdb
import httpx
import pyarrow as pa
from openlakehouse.pipelines.download import SourceError, ask, client

FIRST_YEAR = 2012  # The IRS counts moves in another way since then, and its classes of income are the same since then.
MAY_LACK = 3  # years. A check warns when a year before these is not there.
WHO = "the Internal Revenue Service"


class Kind(NamedTuple):
    file: str  # {y}: year such as 23, {before}: the year before
    columns: dict[str, str]  # our name: name in the source


_FLOW = {"returns": "n1", "people": "n2", "income": "agi"}


def _flow(way: str, mine: str, other: str) -> dict[str, Kind]:
    """The places that people came to or left, with the place on the other side."""
    names = {"state": f"{mine}_statefips", "other_state": f"{other}_statefips"}
    counties = {"county": f"{mine}_countyfips", "other_county": f"{other}_countyfips"}
    return {
        f"county_{way}": Kind(
            f"county{way}flow{{before}}{{y}}.csv", names | counties | {"other_name": f"{other}_countyname"} | _FLOW
        ),
        f"state_{way}": Kind(
            f"state{way}flow{{before}}{{y}}.csv", names | {"other_name": f"{other}_state_name"} | _FLOW
        ),
    }


GROUP = "(total|nonmig|samest|outflow|inflow)_(n1|n2|y1_agi|y2_agi)_[0-6]"  # one column for each age and figure
MOVES: dict[str, Kind] = {
    **_flow("in", "y2", "y1"),
    **_flow("out", "y1", "y2"),
    "groups": Kind(
        "{before}{y}inmigall.csv", {"state": "statefips", "state_name": "state_name", "income_class": "agi_stub"}
    ),
}
INCOMES: dict[str, Kind] = {
    "incomes": Kind(
        "{y}incyallagi.csv",
        {
            "state": "STATEFIPS",
            "county": "COUNTYFIPS",
            "name": "COUNTYNAME",
            "income_class": "agi_stub",
            "returns": "N1",
            "people": "N2",
            "income": "A00100",
            "wages": "A00200",
            "interest": "A00300",
            "dividends": "A00600",
            "business": "A00900",
            "capital_gains": "A01000",
            "unemployment": "A02300",
            "social_security": "A02500",
        },
    )
}
KINDS = MOVES | INCOMES
NAMED_OTHERWISE = {("incomes", 2012): "12cyallagi.csv"}


class Missing(SourceError):
    """The source does not have this file."""


class Loaded(NamedTuple):
    version: str  # when the file was changed
    rows: pa.Table


def file_name(kind: str, year: int) -> str:
    usual = KINDS[kind].file.format(y=f"{year % 100:02}", before=f"{(year - 1) % 100:02}")
    return NAMED_OTHERWISE.get((kind, year), usual)


def load(
    http: httpx.Client, url: str, kind: str, year: int, known: str | None = None, wait_s: float = 1.0
) -> Loaded | None:
    """The kept columns of a file as text, or nothing when the file is still the version ``known``."""
    name = file_name(kind, year)
    r = ask(
        http,
        f"{url}/{name}",
        f"the file {name} of {WHO}",
        wait_s,
        (200, 304, 404),
        headers={"If-Modified-Since": known} if known else None,
    )
    if r.status_code == 404:
        raise Missing(f"There is no file {name} of {WHO} for {year}")
    version = r.headers.get("last-modified", "not known")
    if r.status_code == 304 or version == known:
        return None
    columns = ", ".join(f"nullif(trim(\"{theirs}\"), '') AS {ours}" for ours, theirs in KINDS[kind].columns.items())
    try:
        with tempfile.TemporaryDirectory() as folder:
            saved = Path(folder) / "file.csv"
            # Some years are in UTF-8 and some are not.
            try:
                text = r.content.decode()
            except UnicodeDecodeError:
                text = r.content.decode("latin-1")
            saved.write_text(text, encoding="utf-8", newline="")
            query = "SELECT * FROM read_csv(?, header = true, delim = ',', quote = '\"', all_varchar = true)"
            if kind == "groups":  # 140 columns become rows
                query = f"UNPIVOT ({query}) ON COLUMNS('(?i)^{GROUP}$') INTO NAME figure VALUE amount"
                columns += ", lower(figure) AS figure, trim(amount) AS amount"
            rows = (
                duckdb.connect()
                .sql(f"SELECT {columns} FROM ({query})", params=[str(saved)])  # noqa: S608
                .to_arrow_table()
            )
    except duckdb.Error as e:
        raise SourceError(f"The file {name} of {WHO} has another format: {type(e).__name__} {str(e)[:300]}") from e
    if not rows.num_rows:
        raise SourceError(f"The file {name} of {WHO} has no rows")
    return Loaded(version, rows)


__all__ = ["FIRST_YEAR", "INCOMES", "KINDS", "MOVES", "Loaded", "Missing", "SourceError", "client", "load"]
