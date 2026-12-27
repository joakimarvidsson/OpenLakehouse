"""Download the air quality of the USA since 1980 from the AirData files of the Environmental Protection Agency (EPA):
public domain, without a key.

There are two ZIP files for each year, the air quality index of each county and day and the yearly figures of each
monitor, and one file with every measuring station. Of the monitors only the seven pollutants with a national limit are
kept, each with the one figure that its limit is about: the source repeats a monitor for every limit there ever was."""

from __future__ import annotations

import datetime as dt
import io
import tempfile
import zipfile
from pathlib import Path
from typing import NamedTuple

import duckdb
import httpx
import pyarrow as pa
from openlakehouse.pipelines.download import SourceError, ask, client

FIRST_YEAR = 1980
WHO = "the Environmental Protection Agency"
# Number of the pollutant in the source, and the limit whose figures are kept. Lead was measured in two ways.
FIGURES = {
    "44201": "Ozone 8-hour 2015",
    "88101": "PM25 Annual 2024",
    "81102": "PM10 24-hour 2006",
    "42602": "NO2 1-hour 2010",
    "42401": "SO2 1-hour 2010",
    "42101": "CO 8-hour 1971",
    "14129": "Lead 3-Month 2009",
    "12128": "Lead Quarterly 1978",
}
# A monitor with days of wildfire smoke or dust storms has more than one row. This is the one with all days.
_ALL_DAYS = "\"Event Type\" IN ('No Events', 'Events Included')"
_FIGURES = " OR ".join(
    f"\"Parameter Code\" = '{code}' AND \"Pollutant Standard\" = '{limit}'" for code, limit in FIGURES.items()
)


class Kind(NamedTuple):
    file: str
    columns: dict[str, str]  # our name: name in the source
    rows: str = "true"


_PLACE = {"state": "State Code", "county": "County Code"}
KINDS: dict[str, Kind] = {
    "days": Kind(
        "daily_aqi_by_county_{year}",
        _PLACE
        | {
            "day": "Date",
            "aqi": "AQI",
            "category": "Category",
            "pollutant": "Defining Parameter",
            "station": "Defining Site",
            "stations": "Number of Sites Reporting",
        },
    ),
    "monitors": Kind(
        "annual_conc_by_monitor_{year}",
        _PLACE
        | {
            "site": "Site Num",
            "parameter": "Parameter Code",
            "poc": "POC",
            "duration": "Sample Duration",
            "event_type": "Event Type",
            "valid_days": "Valid Day Count",
            "complete": "Completeness Indicator",
            "mean": "Arithmetic Mean",
            "max_1": "1st Max Value",
            "max_1_at": "1st Max DateTime",
            "max_2": "2nd Max Value",
            "max_2_apart": "2nd Max Non Overlapping Value",
            "max_4": "4th Max Value",
            "p99": "99th Percentile",
            "p98": "98th Percentile",
        },
        f"{_ALL_DAYS} AND ({_FIGURES})",
    ),
    "stations": Kind(
        "aqs_sites",
        _PLACE
        | {
            "site": "Site Number",
            "latitude": "Latitude",
            "longitude": "Longitude",
            "elevation": "Elevation",
            "land_use": "Land Use",
            "setting": "Location Setting",
            "opened": "Site Established Date",
            "closed": "Site Closed Date",
            "name": "Local Site Name",
            "state_name": "State Name",
            "county_name": "County Name",
            "city": "City Name",
            "metro_area": "CBSA Name",
        },
    ),
}


class Loaded(NamedTuple):
    version: str  # when the file was changed
    rows: pa.Table


def load(
    http: httpx.Client,
    url: str,
    kind: str,
    year: int | None = None,
    known: str | None = None,
    may_lack: bool = False,
    wait_s: float = 1.0,
) -> Loaded | None:
    """The kept columns of a file as text, or nothing: when the file is still the version ``known``, or not there yet
    and ``may_lack``."""
    details = KINDS[kind]
    path = f"{details.file.format(year=year)}.zip"
    r = ask(
        http,
        f"{url}/{path}",
        f"the file {path} of {WHO}",
        wait_s,
        (200, 304, 404) if may_lack else (200, 304),
        follow_redirects=True,
        headers={"If-Modified-Since": known} if known else None,
    )
    if r.status_code != 200:
        return None
    version = r.headers.get("last-modified") or dt.datetime.now(dt.UTC).strftime("%a, %d %b %Y %H:%M:%S GMT")
    if version == known:
        return None
    columns = ", ".join(f"nullif(trim(\"{theirs}\"), '') AS {ours}" for ours, theirs in details.columns.items())
    try:
        with zipfile.ZipFile(io.BytesIO(r.content)) as z, tempfile.TemporaryDirectory() as folder:
            (name,) = z.namelist()
            saved = Path(folder) / "file.csv"
            saved.write_bytes(z.read(name))
            rows = (
                duckdb.connect()
                .sql(
                    f"SELECT {columns} FROM read_csv(?, header = true, delim = ',', quote = '\"', all_varchar = true) "  # noqa: S608
                    f"WHERE {details.rows}",
                    params=[str(saved)],
                )
                .to_arrow_table()
            )
    except (zipfile.BadZipFile, duckdb.Error, ValueError) as e:
        raise SourceError(f"The file {path} of {WHO} has another format: {type(e).__name__} {str(e)[:300]}") from e
    if not rows.num_rows:
        raise SourceError(f"The file {path} of {WHO} has no rows that this pipeline knows")
    return Loaded(version, rows)


__all__ = ["FIGURES", "FIRST_YEAR", "KINDS", "Loaded", "SourceError", "client", "load"]
