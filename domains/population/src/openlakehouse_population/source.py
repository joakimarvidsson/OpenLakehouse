"""Download the World Population Prospects of the United Nations: CC BY 3.0 IGO, without a key.

Every second year or so there is an edition with estimates since 1950 and a forecast to 2100. Its files are large, so
they are read only when one of them is another one than the last time."""

from __future__ import annotations

import datetime as dt
import tempfile
import time
from pathlib import Path
from typing import NamedTuple

import duckdb
import httpx
import pyarrow as pa
from openlakehouse.pipelines.download import ATTEMPTS, SourceError

FIRST_EDITION = 2024  # older ones have other files
WHO = "the World Population Prospects of the United Nations"
FILES = {
    "medium": "WPP{edition}_Demographic_Indicators_Medium.csv.gz",
    "others": "WPP{edition}_Demographic_Indicators_OtherVariants.csv.gz",
    "ages": "WPP{edition}_PopulationByAge5GroupSex_Medium.csv.gz",
}
# The world, regions, their parts, countries and areas, and income groups. The rest are groups of the UN's own work.
KINDS = {
    "World": "world",
    "Geographic region": "region",
    "Subregion": "subregion",
    "Country/Area": "country",
    "Income group": "income_group",
}
VARIANTS = (
    *("Lower 95 PI", "Lower 80 PI", "Upper 80 PI", "Upper 95 PI"),
    *("High", "Low", "Constant fertility", "Zero migration"),
)
AREA = ("LocID", "ISO3_code", "LocTypeName", "ParentID", "Location", "Variant", "Time")
FIGURES = (
    *("TPopulation1July", "TPopulationMale1July", "TPopulationFemale1July", "PopDensity", "MedianAgePop", "Births"),
    *("TFR", "Deaths", "LEx", "LExMale", "LExFemale", "IMR", "NetMigrations"),
)
AGES = ("AgeGrp", "AgeGrpStart", "PopMale", "PopFemale", "PopTotal")


class Edition(NamedTuple):
    year: int
    marks: dict[str, str]  # file: what the server says about it, which changes with the file


class Rows(NamedTuple):
    indicators: pa.Table
    ages: pa.Table


def _try(http: httpx.Client, url: str, wait_s: float, into: Path | None = None) -> httpx.Response:
    """The answer without its body, which goes into a file if there is one to write."""
    problem = ""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            with http.stream("GET", url, follow_redirects=True) as r:
                if r.status_code == 200 and into:
                    with into.open("wb") as f:
                        for part in r.iter_bytes(1 << 20):
                            f.write(part)
                if r.status_code in (200, 404):
                    return r
                problem = f"HTTP {r.status_code}"
                if r.status_code != 429 and r.status_code < 500:
                    break
        except httpx.TransportError as e:
            problem = f"{type(e).__name__}: {e}"
        if attempt < ATTEMPTS:
            time.sleep(wait_s * 2**attempt)
    raise SourceError(f"{WHO} at {httpx.URL(url).host} did not answer: {problem}")


def newest(http: httpx.Client, base: str, wait_s: float = 1.0) -> Edition:
    """The newest edition that has all files."""
    for year in range(dt.date.today().year, FIRST_EDITION - 1, -1):
        marks = {}
        for name in FILES.values():
            file = name.format(edition=year)
            r = _try(http, f"{base}/{file}", wait_s)
            if r.status_code == 404:
                break
            marks[file] = " ".join(r.headers.get(h, "") for h in ("last-modified", "content-length")).strip()
        if len(marks) == len(FILES):
            return Edition(year, marks)
    raise SourceError(f"{WHO} at {httpx.URL(base).host} have no edition since {FIRST_EDITION} with the known files")


def rows(http: httpx.Client, base: str, edition: Edition, wait_s: float = 1.0) -> Rows:
    """The rows of the areas and variants above, with the columns above, as text."""
    con = duckdb.connect()
    kinds, variants = (", ".join(f"'{x}'" for x in names) for names in (KINDS, VARIANTS))
    with tempfile.TemporaryDirectory() as folder:

        def read(which: str, columns: tuple[str, ...], where: str = "TRUE") -> str:
            file = FILES[which].format(edition=edition.year)
            path = Path(folder) / file
            if _try(http, f"{base}/{file}", wait_s, path).status_code != 200:
                raise SourceError(f"{file} of {WHO} is gone")
            given = f"read_csv('{path}', all_varchar = true, header = true, delim = ',', quote = '\"')"
            try:
                there = {c for (c, *_) in con.sql(f"DESCRIBE SELECT * FROM {given}").fetchall()}  # noqa: S608
            except duckdb.Error as e:
                raise SourceError(f"{file} of {WHO} is no table: {str(e).splitlines()[0]}") from e
            if lacking := sorted({*AREA, *columns} - there):
                raise SourceError(f"{file} of {WHO} lacks the columns {', '.join(lacking)}")
            names = ", ".join(f'"{c}" AS {c.lower()}' for c in (*AREA, *columns))
            return f"SELECT '{file}' AS file, {names} FROM {given} WHERE LocTypeName IN ({kinds}) AND {where}"  # noqa: S608

        medium, others = read("medium", FIGURES), read("others", FIGURES, f"Variant IN ({variants})")
        indicators = con.sql(f"{medium} UNION ALL {others}").to_arrow_table()
        ages = con.sql(read("ages", AGES)).to_arrow_table()
    if not (indicators.num_rows and ages.num_rows):
        raise SourceError(f"The files of {WHO} have no rows for the world and its countries")
    return Rows(indicators, ages)
