"""Fetch NOAA's Storm Events Database, one file a year, and the earthquake catalogue of the US Geological Survey. No
key. Both are works of the US government and in the public domain."""

from __future__ import annotations

import csv
import gzip
import io
import re
from collections.abc import Iterator

import httpx
from openlakehouse.pipelines.download import SourceError, ask, client, get_text

STORMS = "NOAA's storm events"
QUAKES = "the earthquakes of the USGS"
LEAST_MAGNITUDE = 4.5  # below this, the catalogue misses many outside the USA
# Which columns of the files are kept. The stories of each storm are left out: they are most of the bytes.
STORM_COLUMNS = (
    *("EVENT_ID", "EPISODE_ID", "STATE", "STATE_FIPS", "YEAR", "EVENT_TYPE", "CZ_TYPE", "CZ_FIPS", "CZ_NAME"),
    *("BEGIN_DATE_TIME", "END_DATE_TIME", "CZ_TIMEZONE", "INJURIES_DIRECT", "INJURIES_INDIRECT", "DEATHS_DIRECT"),
    *("DEATHS_INDIRECT", "DAMAGE_PROPERTY", "DAMAGE_CROPS", "MAGNITUDE", "MAGNITUDE_TYPE", "TOR_F_SCALE"),
    *("BEGIN_LAT", "BEGIN_LON"),
)
QUAKE_COLUMNS = ("id", "time", "latitude", "longitude", "depth", "mag", "magType", "place", "type", "status", "updated")
_FILE = re.compile(r"StormEvents_details-ftp_v1\.0_d(\d{4})_c(\d{8})\.csv\.gz")

csv.field_size_limit(10_000_000)  # some stories are long


def storm_files(http: httpx.Client, url: str, wait_s: float = 2.0) -> dict[int, str]:
    """The newest file of each year. NOAA replaces a year's file when it corrects or adds storms, under a new name."""
    newest: dict[int, str] = {}
    for m in sorted(_FILE.finditer(get_text(http, f"{url}/", {}, STORMS, wait_s)), key=lambda m: m.group(2)):
        newest[int(m.group(1))] = m.group(0)
    if not newest:
        raise SourceError(f"{STORMS}: the list of files has a format that this pipeline does not know")
    return newest


def _columns(rows: Iterator[list[str]], wanted: tuple[str, ...], what: str) -> dict[str, list[str | None]]:
    head = next(rows, [])
    if missing := [c for c in wanted if c not in head]:
        raise SourceError(f"{what} have a format that this pipeline does not know, without {', '.join(missing)}")
    at = [head.index(c) for c in wanted]
    found = [[r[i] or None for i in at] for r in rows if len(r) == len(head)]
    return {c: [r[i] for r in found] for i, c in enumerate(wanted)}


def storms(http: httpx.Client, url: str, file: str, wait_s: float = 2.0) -> dict[str, list[str | None]]:
    packed = ask(http, f"{url}/{file}", STORMS, wait_s).content
    try:
        with gzip.open(io.BytesIO(packed), "rt", encoding="utf-8", errors="replace", newline="") as f:
            return _columns(csv.reader(f), STORM_COLUMNS, STORMS)
    except (OSError, EOFError) as e:
        raise SourceError(f"{STORMS}: {file} cannot be unpacked: {e}") from e


def earthquakes(http: httpx.Client, url: str, year: int, wait_s: float = 2.0) -> dict[str, list[str | None]]:
    question = {
        "format": "csv",
        "starttime": f"{year}-01-01",
        "endtime": f"{year + 1}-01-01",
        "minmagnitude": str(LEAST_MAGNITUDE),
        "orderby": "time-asc",
    }
    text = get_text(http, f"{url}/query", question, QUAKES, wait_s)
    return _columns(csv.reader(io.StringIO(text)), QUAKE_COLUMNS, QUAKES)


__all__ = ["QUAKE_COLUMNS", "STORM_COLUMNS", "SourceError", "client", "earthquakes", "storm_files", "storms"]
