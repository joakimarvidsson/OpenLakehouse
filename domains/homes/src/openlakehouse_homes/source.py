"""Download the Building Permits Survey from the US Census Bureau: public domain, without a key.

There is one text file for each year with all counties and one with all states, and for the newest year one that has
the months so far. A line has four sizes of buildings, each with buildings, homes and value, and then the same again
without the estimates for offices that did not answer."""

from __future__ import annotations

import csv
import re
from typing import NamedTuple

import httpx
import pyarrow as pa
from openlakehouse.pipelines.download import SourceError, ask, client, listing

FIRST_YEAR = 1980  # counties begin in 1990
WHO = "the US Census Bureau"
AREAS = {"county": ("County", "co"), "state": ("State", "st")}
SIZES = ("1", "2", "3_4", "5")  # homes in a building; 5 is five or more
FIGURES = tuple(f"{what}_{size}" for size in SIZES for what in ("buildings", "homes", "value"))
COLUMNS = {
    "county": ("survey", "state", "county", "region", "division", "name", *FIGURES, *(f"told_{f}" for f in FIGURES)),
    "state": ("survey", "state", "region", "division", "name", *FIGURES, *(f"told_{f}" for f in FIGURES)),
}
ALL_COLUMNS = COLUMNS["county"]


class File(NamedTuple):
    area: str
    year: int
    so_far: int  # last month of the months so far, or 0 for the whole year
    path: str
    version: str  # the name, and when the Bureau wrote it


def files(http: httpx.Client, url: str, first_year: int, wait_s: float = 1.0) -> list[File]:
    """The file of each year, and the newest one of the months so far with the same months of the year before."""
    found = []
    for area, (folder, start) in AREAS.items():
        names = listing(http, f"{url}/{folder}", WHO, wait_s)
        years = {int(m[1]): n for n in names if (m := re.fullmatch(rf"{start}(\d{{4}})a\.txt", n))}
        months = {  # 98 is 1998
            (int(m[1]) + (1900 if int(m[1]) >= 80 else 2000), int(m[2])): n
            for n in names
            if (m := re.fullmatch(rf"{start}(\d\d)(\d\d)y\.txt", n))
        }
        wanted = [(year, 0, name) for year, name in sorted(years.items()) if year >= first_year]
        if not wanted or not months:
            raise SourceError(f"{WHO} has no files of building permits ({area}) since {first_year} any more")
        year, month = max(months)
        if (year - 1, month) not in months:
            raise SourceError(f"{WHO} has the months of {year}, and not those of {year - 1}")
        wanted += [(y, month, months[y, month]) for y in (year - 1, year)]
        found += [
            File(area, year, so_far, f"{folder}/{name}", f"{name} {names[name]}".strip())
            for year, so_far, name in wanted
        ]
    return found


def load(http: httpx.Client, url: str, file: File, wait_s: float = 1.0) -> pa.Table:
    """The lines of a file as text. The first lines are headers, and a line can be empty. Old files have
    the sign of DOS for the end of a file."""
    what = f"The file {file.path} of {WHO}"
    text = ask(http, f"{url}/{file.path}", what, wait_s, follow_redirects=True).content.decode("cp1252")
    columns = COLUMNS[file.area]
    lines = [[cell.strip() for cell in line] for line in csv.reader(text.replace("\x1a", "").splitlines())]
    lines = [line for line in lines[2:] if any(line)]
    if not lines:
        raise SourceError(f"{what} is empty")
    if wrong := next((line for line in lines if len(line) != len(columns) or not line[0].isdigit()), None):
        raise SourceError(f"{what} has another format: {','.join(wrong)[:200]}")
    rows = {name: [line[i] for line in lines] for i, name in enumerate(columns)}
    return pa.table({name: rows.get(name, [None] * len(lines)) for name in ALL_COLUMNS}, _TEXT)


_TEXT = pa.schema([(name, pa.string()) for name in ALL_COLUMNS])

__all__ = ["ALL_COLUMNS", "FIGURES", "FIRST_YEAR", "File", "SourceError", "client", "files", "load"]
