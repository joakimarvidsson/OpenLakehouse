"""Download daily measurements from the US National Centers for Environmental Information (NOAA).

The data set is the Global Historical Climatology Network, Daily. Only stations that the US government runs are
accepted: their measurements are in the public domain, which does not hold for every other country in the data set.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import re
from collections.abc import Iterator

import httpx
from openlakehouse.pipelines.download import SourceError, client, get_text

ELEMENTS = ("TMAX", "TMIN", "PRCP", "SNOW", "SNWD", "AWND")
PLACE = ("STATION", "NAME", "LATITUDE", "LONGITUDE", "ELEVATION", "DATE")
COLUMNS = (*PLACE, *(c for e in ELEMENTS for c in (e, f"{e}_ATTRIBUTES")))
# USW: weather service offices and airports, USC: the weather service's cooperative stations.
STATION = re.compile(r"US[WC]\d{8}")
STATIONS_A_REQUEST = 10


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


def fetch(
    url: str,
    stations: list[str],
    start: dt.date,
    end: dt.date,
    transport: httpx.BaseTransport | None = None,
    wait_s: float = 1.0,
) -> Iterator[list[dict[str, str | None]]]:
    """The measurements of ``stations`` from ``start`` to ``end``, one request for ten stations and a year at a time."""
    with client(transport) as http:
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
                yield parse(get_text(http, url, params, "The weather service", wait_s))
