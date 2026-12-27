"""Download the monthly climate of the USA since 1895 from the National Centers for Environmental Information (NOAA):
public domain, without a key.

The data set is nClimDiv. It has one text file for each figure, for counties and for states, with a year in each line.
The name of a file ends with the day on which it was made, and all are made anew each month."""

from __future__ import annotations

import re
import tempfile
from pathlib import Path
from typing import NamedTuple

import duckdb
import httpx
import pyarrow as pa
from openlakehouse.pipelines.download import SourceError, ask, client

FIRST_YEAR = 1895
WHO = "the National Centers for Environmental Information"
# Our name: name in the source, and its number in the lines of a file
FIGURES: dict[str, tuple[str, str]] = {
    "mean": ("tmpc", "02"),
    "high": ("tmax", "27"),
    "low": ("tmin", "28"),
    "precipitation": ("pcpn", "01"),
    "drought": ("pdsi", "05"),
}
AREAS = {"county": "cy", "state": "st"}
MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
# A place has five digits in the files of counties, and three and a division that is always 0 in those of states.
_PLACE = {"county": "line[1:5]", "state": "line[1:3]"}
_LINE = {"county": 11, "state": 10}  # characters before the first month


class File(NamedTuple):
    part: str
    name: str  # with the version and the day


class Loaded(NamedTuple):
    file: File
    rows: pa.Table


def files(http: httpx.Client, url: str, wait_s: float = 1.0) -> list[File]:
    """The newest file of each figure, all of the same day."""
    page = ask(http, f"{url}/", f"the list of files of {WHO}", wait_s, follow_redirects=True).text
    found = []
    for area, ending in AREAS.items():
        for figure, (name, _) in FIGURES.items():
            names = set(re.findall(rf"climdiv-{name}{ending}-v[0-9.]+-[0-9]{{8}}(?![0-9])", page))
            if not names:
                raise SourceError(f"{WHO} has no file climdiv-{name}{ending} any more")
            found.append(File(f"{area}_{figure}", max(names, key=lambda n: n[-8:])))
    days = {f.name[-8:] for f in found}
    if len(days) > 1:
        raise SourceError(f"{WHO} is just replacing its files: those of {', '.join(sorted(days))} are there. Try later")
    return found


def load(http: httpx.Client, url: str, file: File, wait_s: float = 1.0) -> Loaded:
    """The lines of a file cut into place, year and twelve months, as text."""
    area, figure = file.part.split("_")
    content = ask(http, f"{url}/{file.name}", f"the file {file.name} of {WHO}", wait_s, follow_redirects=True).content
    start, code = _LINE[area], FIGURES[figure][1]
    months = ", ".join(
        f"trim(line[{start + 1 + 7 * n}:{start + 7 + 7 * n}]) AS {month}" for n, month in enumerate(MONTHS)
    )
    with tempfile.TemporaryDirectory() as folder:
        saved = Path(folder) / "file.txt"
        saved.write_bytes(content)
        con = duckdb.connect()
        con.execute(
            "CREATE TABLE lines AS SELECT line FROM read_csv(?, columns = {'line': 'VARCHAR'}, header = false, "
            "delim = '\x01', quote = '', escape = '') WHERE trim(line) <> ''",
            [str(saved)],
        )
    pattern = rf"\d{{{start - 6}}}{code}\d{{4}}( *-?\d*\.\d+){{12}} *"
    ((lines, odd),) = con.execute(
        "SELECT count(*), min(line) FILTER (NOT regexp_full_match(line, ?)) FROM lines", [pattern]
    ).fetchall()
    if not lines or odd:
        raise SourceError(f"The file {file.name} of {WHO} has another format: {(odd or 'it is empty')[:120]}")
    rows = con.sql(
        f"SELECT {_PLACE[area]} AS place, line[{start - 3}:{start}] AS year, {months} FROM lines"  # noqa: S608
    ).to_arrow_table()
    return Loaded(file, rows)


__all__ = ["AREAS", "FIGURES", "FIRST_YEAR", "MONTHS", "File", "Loaded", "SourceError", "client", "files", "load"]
