"""Download three files of the BIS: the policy rates of central banks, by day and by month, consumer prices by month,
and house prices by quarter.

They need no key. The BIS lets everybody use its statistics when it is named, and when a paid product does not cost more
because of them.
"""

from __future__ import annotations

import hashlib
import io
import zipfile
import zlib
from collections.abc import Iterator, Mapping
from typing import NamedTuple

import httpx
import pyarrow as pa
import pyarrow.compute as pc
from openlakehouse.pipelines.download import SourceError, ask, client
from pyarrow import csv

FILES = {
    "policy_rates": "WS_CBPOL_csv_flat.zip",
    "consumer_prices": "WS_LONG_CPI_csv_flat.zip",
    "house_prices": "WS_SPP_csv_flat.zip",
}
# Our name of each column, and that of the BIS.
COLUMNS = {
    "frequency": "FREQ:Frequency",
    "area": "REF_AREA:Reference area",
    "unit": "UNIT_MEASURE:Unit of measure",
    "period": "TIME_PERIOD:Time period or range",
    "value": "OBS_VALUE:Observation Value",
    "status": "OBS_STATUS:Observation Status",
}
# Only house prices are there twice: as they are, and after inflation.
PRICE_KIND = {"price_kind": "VALUE:Value"}
# Long texts that are the same on every row of a country: kept once.
NOTES = {
    "central_bank": "SOURCE_REF:Publication Source",
    "compilation": "COMPILATION:Compilation",
    "breaks": "SUPP_INFO_BREAKS:Supplemental information and breaks",
}
LARGEST = 4_000_000_000  # bytes of a file once it is unpacked; today 482 million


class Edition(NamedTuple):
    digest: str  # of the file, so that the same one is not stored twice
    rows: pa.Table
    notes: pa.Table  # one row for each country, only of the policy rates


def batches(body: bytes, what: str, wanted: Mapping[str, str]) -> Iterator[pa.Table]:
    """The rows of a file of the BIS as text, in parts, because it unpacks to a hundred times its size. ``wanted`` has
    our name of each column and that of the BIS."""
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as z:
            (member,) = [i for i in z.infolist() if i.filename.endswith(".csv")]
            if member.file_size > LARGEST:
                raise SourceError(f"{what} is larger than expected: {member.file_size} bytes")
            with z.open(member) as f:
                reader = csv.open_csv(
                    f,
                    read_options=csv.ReadOptions(block_size=16 << 20),
                    parse_options=csv.ParseOptions(newlines_in_values=True),
                    convert_options=csv.ConvertOptions(
                        include_columns=list(wanted.values()),
                        column_types={c: pa.string() for c in wanted.values()},
                        strings_can_be_null=True,
                        null_values=[""],
                    ),
                )
                for batch in reader:
                    yield pa.Table.from_batches([batch]).rename_columns(list(wanted))
    except (zipfile.BadZipFile, zlib.error, ValueError) as e:  # Arrow's errors are ValueErrors, and so is no CSV inside
        raise SourceError(f"{what} cannot be read: {str(e)[:300]}") from e
    except pa.ArrowKeyError as e:
        raise SourceError(f"{what} has another format: {str(e)[:300]}") from e


def read(body: bytes, name: str) -> tuple[pa.Table, pa.Table]:
    """The rows as delivered, as text, and the notes on each country."""
    own = PRICE_KIND if name == "house_prices" else {}
    wanted = COLUMNS | own | (NOTES if name == "policy_rates" else {})
    parts, notes = [], {}
    for rows in batches(body, f"the file {name} of the BIS", wanted):
        for area in pc.unique(rows["area"]).to_pylist() if name == "policy_rates" else []:
            first = rows.slice(pc.index(rows["area"], area).as_py(), 1).to_pylist()[0]
            notes[area] = {"area": area} | {k: first[k] for k in NOTES}
        parts.append(rows.select([*COLUMNS, *own]))
    schema = pa.schema([(c, pa.string()) for c in ("area", *NOTES)])
    empty = pa.schema([(c, pa.string()) for c in (*COLUMNS, *own)]).empty_table()
    return pa.concat_tables([empty, *parts]), pa.Table.from_pylist(list(notes.values()), schema)


def fetch(http: httpx.Client, url: str, name: str, wait_s: float = 1.0) -> Edition:
    body = ask(http, f"{url}/{FILES[name]}", f"the file {name} of the BIS", wait_s, follow_redirects=True).content
    return Edition(hashlib.sha256(body).hexdigest(), *read(body, name))


__all__ = ["COLUMNS", "FILES", "NOTES", "PRICE_KIND", "SourceError", "batches", "client", "fetch", "read"]
