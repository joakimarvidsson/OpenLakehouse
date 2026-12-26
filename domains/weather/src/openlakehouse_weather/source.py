"""Download daily measurements from the US National Centers for Environmental Information (NOAA).

The data set is the Global Historical Climatology Network, Daily. Only stations that the US government runs are
accepted: their measurements are in the public domain, which does not hold for every other country in the data set.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import re
import time
from collections.abc import Iterator

import httpx

ELEMENTS = ("TMAX", "TMIN", "PRCP", "SNOW", "SNWD", "AWND")
PLACE = ("STATION", "NAME", "LATITUDE", "LONGITUDE", "ELEVATION", "DATE")
COLUMNS = (*PLACE, *(c for e in ELEMENTS for c in (e, f"{e}_ATTRIBUTES")))
# USW: weather service offices and airports, USC: the weather service's cooperative stations.
STATION = re.compile(r"US[WC]\d{8}")
STATIONS_A_REQUEST = 10
ATTEMPTS = 4


class SourceError(RuntimeError):
    """The service did not answer with data in the format this pipeline knows."""


def years(start: dt.date, end: dt.date) -> Iterator[tuple[dt.date, dt.date]]:
    while start <= end:
        last = min(end, dt.date(start.year, 12, 31))
        yield start, last
        start = last + dt.timedelta(days=1)


def parse(text: str) -> list[dict[str, str | None]]:
    """The rows as delivered, as text. The service leaves out columns that no row has, and answers a request without any
    data with a header of its own."""
    reader = csv.DictReader(io.StringIO(text))
    rows = list(reader)
    if not rows:
        return []
    missing = [c for c in PLACE if c not in (reader.fieldnames or [])]
    if missing:
        raise SourceError(f"The weather service answered without the columns {', '.join(missing)}: {text[:200]!r}")
    return [{c.lower(): (r.get(c) or None) for c in COLUMNS} for r in rows]


def _get(client: httpx.Client, url: str, params: dict[str, str], wait_s: float) -> str:
    for attempt in range(1, ATTEMPTS + 1):
        problem = ""
        try:
            r = client.get(url, params=params)
            if r.status_code == 200:
                return r.text
            problem = f"HTTP {r.status_code}: {r.text[:300]}"
            if r.status_code != 429 and r.status_code < 500:
                break
        except httpx.TransportError as e:
            problem = f"{type(e).__name__}: {e}"
        if attempt < ATTEMPTS:
            time.sleep(wait_s * 2**attempt)
    raise SourceError(f"The weather service at {httpx.URL(url).host} did not answer: {problem}")


def fetch(
    url: str,
    stations: list[str],
    start: dt.date,
    end: dt.date,
    transport: httpx.BaseTransport | None = None,
    wait_s: float = 1.0,
) -> Iterator[list[dict[str, str | None]]]:
    """The measurements of ``stations`` from ``start`` to ``end``, one request for ten stations and a year at a time."""
    with httpx.Client(timeout=httpx.Timeout(120, connect=15), transport=transport) as client:
        for first, last in years(start, end):
            for i in range(0, len(stations), STATIONS_A_REQUEST):
                params = {
                    "dataset": "daily-summaries",
                    "stations": ",".join(stations[i : i + STATIONS_A_REQUEST]),
                    "startDate": first.isoformat(),
                    "endDate": last.isoformat(),
                    "dataTypes": ",".join(ELEMENTS),
                    "includeAttributes": "true",
                    "includeStationName": "true",
                    "includeStationLocation": "1",
                    "format": "csv",
                }
                yield parse(_get(client, url, params, wait_s))
