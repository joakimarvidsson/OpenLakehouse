"""Download the flights of a month from the US Bureau of Transportation Statistics (BTS), the names of the airlines from
there too, and the airports from OurAirports. No key, all in the public domain.

A month is one file of 30 MB that unpacks to 260 MB, with 110 columns. 28 of them are kept: the others repeat these in
another form, or are about the rare flights that were diverted more than once."""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import shutil
import tempfile
import zipfile
import zlib
from pathlib import Path
from typing import NamedTuple

import duckdb
import httpx
import pyarrow as pa
from openlakehouse.pipelines.download import SourceError, ask, client

MONTH_FILE = "PREZIP/On_Time_Reporting_Carrier_On_Time_Performance_1987_present_{y}_{m}.zip"
AIRLINES_FILE = "Download_Lookup.asp?Y11x72=Y_haVdhR_PNeeVRef"  # the list "unique carriers", as the site calls it
# The names in that list of the airlines that reported flights in 2025 and 2026. For when the list is gone.
KNOWN_AIRLINES = {
    "9E": "Endeavor Air Inc.",
    "AA": "American Airlines Inc.",
    "AS": "Alaska Airlines Inc.",
    "B6": "JetBlue Airways",
    "DL": "Delta Air Lines Inc.",
    "F9": "Frontier Airlines Inc.",
    "G4": "Allegiant Air",
    "HA": "Hawaiian Airlines Inc.",
    "MQ": "Envoy Air",
    "NK": "Spirit Air Lines",
    "OH": "PSA Airlines Inc.",
    "OO": "SkyWest Airlines Inc.",
    "UA": "United Air Lines Inc.",
    "WN": "Southwest Airlines Co.",
    "YX": "Republic Airline",
}
AIRPORTS_FILE = "airports.csv"
LARGEST = 1_000_000_000  # bytes of a month once it is unpacked; today 260 million

# Our name of each column, and that of the BTS.
COLUMNS = {
    "flight_date": "FlightDate",
    "airline": "Reporting_Airline",
    "flight_number": "Flight_Number_Reporting_Airline",
    "tail_number": "Tail_Number",
    "origin": "Origin",
    "origin_city": "OriginCityName",
    "origin_state": "OriginState",
    "origin_state_name": "OriginStateName",
    "dest": "Dest",
    "dest_city": "DestCityName",
    "dest_state": "DestState",
    "dest_state_name": "DestStateName",
    "scheduled_departure": "CRSDepTime",
    "scheduled_arrival": "CRSArrTime",
    "departure_delay": "DepDelay",
    "arrival_delay": "ArrDelay",
    "taxi_out": "TaxiOut",
    "taxi_in": "TaxiIn",
    "air_time": "AirTime",
    "cancelled": "Cancelled",
    "cancellation_code": "CancellationCode",
    "diverted": "Diverted",
    "distance_miles": "Distance",
    "carrier_delay": "CarrierDelay",
    "weather_delay": "WeatherDelay",
    "nas_delay": "NASDelay",
    "security_delay": "SecurityDelay",
    "late_aircraft_delay": "LateAircraftDelay",
}
AIRPORT_COLUMNS = {
    "iata_code": "iata_code",
    "airport_name": "name",
    "kind": "type",
    "latitude": "latitude_deg",
    "longitude": "longitude_deg",
    "elevation_ft": "elevation_ft",
    "country": "iso_country",
    "municipality": "municipality",
    "keywords": "keywords",
}


class Edition(NamedTuple):
    mark: str  # when the site says that the file changed, or its digest: the same one is not loaded twice
    rows: pa.Table


def _read_month(body: bytes, what: str) -> pa.Table:
    wanted = ", ".join(f'"{theirs}" AS {ours}' for ours, theirs in COLUMNS.items())
    try:
        with tempfile.TemporaryDirectory() as folder, zipfile.ZipFile(io.BytesIO(body)) as z:
            (member,) = [i for i in z.infolist() if i.filename.endswith(".csv")]
            if member.file_size > LARGEST:
                raise SourceError(f"{what} is larger than expected: {member.file_size} bytes")
            file = Path(folder) / "month.csv"
            with z.open(member) as packed, file.open("wb") as out:
                shutil.copyfileobj(packed, out)
            return duckdb.execute(
                f"SELECT {wanted} FROM read_csv(?, all_varchar = true, header = true, encoding = 'latin-1', "  # noqa: S608
                "delim = ',', quote = '\"', null_padding = true)",
                [str(file)],
            ).to_arrow_table()
    except (zipfile.BadZipFile, zlib.error, ValueError) as e:  # ValueError: no CSV inside, or more than one
        raise SourceError(f"{what} cannot be read: {str(e)[:300]}") from e
    except duckdb.Error as e:
        raise SourceError(f"{what} has another format: {str(e)[:300]}") from e


def month(http: httpx.Client, url: str, first: dt.date, known: str | None, wait_s: float = 1.0) -> Edition | None | str:
    """The flights of a month, or "same" when it is the edition that is ``known``, or None when the BTS has not
    published the month."""
    what = f"the flights of {first:%B %Y}"
    file = MONTH_FILE.format(y=first.year, m=first.month)
    headers = {"If-Modified-Since": known} if known and known.endswith("GMT") else {}
    r = ask(http, f"{url}/{file}", what, wait_s, (200, 304, 404), headers=headers, follow_redirects=True)
    if r.status_code == 404:
        return None
    mark = "" if r.status_code == 304 else r.headers.get("last-modified") or hashlib.sha256(r.content).hexdigest()
    return "same" if mark in ("", known) else Edition(mark, _read_month(r.content, what))


def _lines(text: str, wanted: dict[str, str], what: str) -> pa.Table:
    rows = csv.DictReader(io.StringIO(text))
    if missing := set(wanted.values()) - set(rows.fieldnames or ()):
        raise SourceError(f"{what} has another format: no column {', '.join(sorted(missing))}")
    schema = pa.schema([(c, pa.string()) for c in wanted])
    return pa.Table.from_pylist([{ours: r[theirs] or None for ours, theirs in wanted.items()} for r in rows], schema)


def airlines(http: httpx.Client, url: str, wait_s: float = 1.0) -> pa.Table:
    text = ask(http, f"{url}/{AIRLINES_FILE}", "the names of the airlines", wait_s, follow_redirects=True).text
    return _lines(text, {"airline": "Code", "airline_name": "Description"}, "the list of airlines")


def airports(http: httpx.Client, url: str, wait_s: float = 1.0) -> pa.Table:
    """The airports that have a code of three letters: 9,000 of 85,000 airfields."""
    text = ask(http, f"{url}/{AIRPORTS_FILE}", "the list of airports", wait_s, follow_redirects=True).text
    rows = _lines(text, AIRPORT_COLUMNS, "the list of airports")
    return rows.filter(rows["iata_code"].is_valid())


def known_airlines() -> pa.Table:
    return pa.table({"airline": list(KNOWN_AIRLINES), "airline_name": list(KNOWN_AIRLINES.values())})


__all__ = ["COLUMNS", "SourceError", "airlines", "airports", "client", "known_airlines", "month"]
