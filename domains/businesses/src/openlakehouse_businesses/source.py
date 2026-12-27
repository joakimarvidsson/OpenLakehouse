"""Download County Business Patterns from the US Census Bureau: public domain, without a key.

Each year has a folder with one zip for counties, one for states and one for the country. A row is an industry in a
place. Industries are numbered by the North American Industry Classification System (NAICS): ``31----`` is a sector,
``3121//`` a group in it and ``312120`` an industry. The names of industries and counties are in lists of their own."""

from __future__ import annotations

import csv
import io
import re
import tempfile
import zipfile
from pathlib import Path
from typing import NamedTuple

import duckdb
import httpx
import pyarrow as pa
from openlakehouse.pipelines.download import SourceError, ask, client

FIRST_YEAR = 2012  # before, industries were numbered in another way and more numbers were kept secret
WHO = "the US Census Bureau"
AREAS = {"county": "co", "state": "st", "usa": "us"}
DATA = "datasets"
LISTS = {
    "industry": ("technical-documentation/reference/naics-descriptions", r"naics(20\d\d)\.txt"),
    "county": ("technical-documentation/reference/state-county-geography-reference", r"georef([0-7]\d)\.txt"),
}
# Which rows are kept of a file: the total and the sectors, and one more level that says more
_LEVELS = {
    "county": r"------|\d\d----|\d{4}//",
    "state": r"------|\d\d----|\d{6}",
    "usa": r"------|\d\d----|\d{6}",
}
_PLACE = {"county": "fipstate || fipscty", "state": "fipstate", "usa": "'US'"}
COLUMNS = ("place", "naics", "emp_nf", "emp", "ap_nf", "ap", "est")
_ROW = re.compile(r'href="([^"/?]+)/?"[^>]*>[^<]*</a>\s*</td>\s*<td[^>]*>\s*(\d{4}-\d\d-\d\d \d\d:\d\d)?')


class File(NamedTuple):
    area: str
    year: int
    path: str
    version: str  # the name, and when the Bureau wrote it


def _folder(http: httpx.Client, url: str, wait_s: float) -> dict[str, str]:
    """Names in a folder, and when each was written."""
    page = ask(http, f"{url}/", f"the list of files of {WHO}", wait_s, follow_redirects=True).text
    return dict(_ROW.findall(page))


def files(http: httpx.Client, url: str, first_year: int, wait_s: float = 1.0) -> list[File]:
    """The three files of each year since ``first_year``. A year without all three is not ready yet."""
    years = sorted(int(n) for n in _folder(http, f"{url}/{DATA}", wait_s) if re.fullmatch(r"\d{4}", n))
    found = []
    for year in (y for y in years if y >= first_year):
        names = _folder(http, f"{url}/{DATA}/{year}", wait_s)
        wanted = {area: f"cbp{year % 100:02}{ending}.zip" for area, ending in AREAS.items()}
        if all(name in names for name in wanted.values()):
            found += [
                File(area, year, f"{DATA}/{year}/{name}", f"{name} {names[name]}".strip())
                for area, name in wanted.items()
            ]
    if not found:
        raise SourceError(f"{WHO} has no files of businesses since {first_year} any more")
    return found


def load(http: httpx.Client, url: str, file: File, wait_s: float = 1.0) -> pa.Table:
    """The rows of a file, as text. Of states and the country only those of all kinds of companies together."""
    what = f"the file {file.path} of {WHO}"
    content = ask(http, f"{url}/{file.path}", what, wait_s, follow_redirects=True).content
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as z, tempfile.TemporaryDirectory() as folder:
            (name,) = z.namelist()
            saved = Path(folder) / "file.txt"
            saved.write_bytes(z.read(name))
            con = duckdb.connect()
            # The file of 2015 has its headers in capital letters, so each column gets its name here.
            kept = "" if file.area == "county" else "AND lfo = '-'"
            rows = con.execute(
                f"SELECT {_PLACE[file.area]} AS place, {', '.join(f'{c} AS {c}' for c in COLUMNS[1:])} "  # noqa: S608
                f"FROM read_csv(?, all_varchar = true, header = true) "
                f"WHERE regexp_full_match(naics, '{_LEVELS[file.area]}') {kept}",
                [str(saved)],
            ).to_arrow_table()
    except (zipfile.BadZipFile, duckdb.Error, ValueError) as e:
        raise SourceError(f"{what[0].upper()}{what[1:]} has another format: {str(e)[:200]}") from None
    if not rows.num_rows:
        raise SourceError(f"{what[0].upper()}{what[1:]} is empty")
    return rows


def names(http: httpx.Client, url: str, wait_s: float = 1.0) -> list[dict[str, str | int]]:
    """Names of industries and counties. ``since`` is the first year that a list is for."""
    found: list[dict[str, str | int]] = []
    for kind, (folder, pattern) in LISTS.items():
        lists = {}
        for name in _folder(http, f"{url}/{folder}", wait_s):
            if m := re.fullmatch(pattern, name):
                lists[int(m[1]) if len(m[1]) == 4 else 2000 + int(m[1])] = name
        for since, name in sorted(lists.items()):
            if since < FIRST_YEAR:
                continue
            body = ask(http, f"{url}/{folder}/{name}", f"the list {name} of {WHO}", wait_s, follow_redirects=True)
            for row in list(csv.reader(io.StringIO(body.content.decode("cp1252"))))[1:]:
                if row:
                    # A letter of Doña Ana was lost in the source.
                    found.append(
                        {
                            "kind": kind,
                            "since": since,
                            "code": "".join(row[:-1]),
                            "name": row[-1].strip().replace("±", "ñ"),
                        }
                    )
        if not any(f["kind"] == kind for f in found):
            raise SourceError(f"{WHO} has no list of names ({kind}) any more")
    return found


__all__ = ["AREAS", "COLUMNS", "FIRST_YEAR", "File", "SourceError", "client", "files", "load", "names"]
