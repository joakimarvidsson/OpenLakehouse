"""Download GCAT, the General Catalog of Artificial Space Objects of J. McDowell: CC BY 4.0, without a key.

Its tables are text with tabs. The first line has the names of the columns after a ``#``, and other lines that begin
with ``#`` are remarks, such as the date of the newest change."""

from __future__ import annotations

import csv
import io
import re

import httpx
import pyarrow as pa
from openlakehouse.pipelines.download import SourceError, ask

WHO = "the space catalogue GCAT"
# Table of Bronze: where the file is, and the columns that are kept
FILES: dict[str, tuple[str, tuple[str, ...]]] = {
    "launches_raw": (
        "launch/launch.tsv",
        (
            *("Launch_Tag", "Launch_Date", "LV_Type", "Flight", "Mission", "Launch_Site", "Launch_Pad", "OrbPay"),
            *("Agency", "LaunchCode", "Group", "Category"),
        ),
    ),
    "sites_raw": (
        "tables/sites.tsv",
        ("Site", "UCode", "StateCode", "ShortName", "Name", "Longitude", "Latitude", "ShortEName", "EName"),
    ),
    "organizations_raw": (
        "tables/orgs.tsv",
        ("Code", "StateCode", "Class", "ShortName", "Name", "ShortEName", "EName"),
    ),
    "rockets_raw": (
        "tables/lv.tsv",
        (
            *("LV_Name", "LV_Family", "LV_Manufacturer", "LV_Variant", "Length", "Diameter", "Launch_Mass"),
            *("LEO_Capacity", "GTO_Capacity", "GenericName"),
        ),
    ),
    "objects_raw": (
        "derived/currentcat.tsv",
        (
            *("JCAT", "Satcat", "Piece", "Active", "Type", "Name", "LDate", "Owner", "State", "SDate"),
            *("ExpandedStatus", "DDate", "Period", "Perigee", "Apogee", "Inc", "OpOrbit"),
        ),
    ),
}
# Launches into orbit and beyond. The list also has 68,000 missiles and sounding rockets, which are left out.
INTO_SPACE = ("O", "D")
_CHANGED = re.compile(r"^# Updated (.+?)\s*$", re.M)


def changed(http: httpx.Client, base: str, wait_s: float = 1.0) -> dict[str, str]:
    """What the server says about each file, which changes with the file."""
    marks = {}
    for table, (path, _) in FILES.items():
        r = ask(http, f"{base}/{path}", WHO, wait_s, method="HEAD", follow_redirects=True)
        marks[table] = " ".join(r.headers.get(h, "") for h in ("last-modified", "content-length")).strip()
    return marks


def rows(http: httpx.Client, base: str, table: str, wait_s: float = 1.0) -> pa.Table:
    """The rows of a file as text, with the columns above. A dash means that there is nothing."""
    path, columns = FILES[table]
    # Not every name is valid UTF-8, and one bad letter must not stop the rest.
    text = ask(http, f"{base}/{path}", WHO, wait_s, follow_redirects=True).content.decode("utf-8", "replace")
    if not (text.startswith("#") and _CHANGED.search(text[:5000])):
        raise SourceError(f"{path} of {WHO} is no table with a date of its newest change")
    lines = csv.reader(io.StringIO(text), delimiter="\t", quoting=csv.QUOTE_NONE)
    names = [name.lstrip("#").strip() for name in next(lines)]
    if lacking := [c for c in columns if c not in names]:
        raise SourceError(f"{path} of {WHO} lacks the columns {', '.join(lacking)}")
    places = [names.index(c) for c in columns]
    kept: list[list[str | None]] = []
    for line in lines:
        if not line or line[0].startswith("#"):
            continue
        if len(line) != len(names):
            raise SourceError(f"{path} of {WHO} has a row with {len(line)} columns in place of {len(names)}: {line[0]}")
        row = [None if line[i].strip() in ("", "-") else line[i].strip() for i in places]
        if table != "launches_raw" or (row[columns.index("LaunchCode")] or "").startswith(INTO_SPACE):
            kept.append(row)
    if not kept:
        raise SourceError(f"{path} of {WHO} has no rows")
    return pa.table(
        {c.lower(): pa.array(values, pa.string()) for c, values in zip(columns, zip(*kept, strict=True), strict=True)}
    )
