"""Download the house prices of the Federal Housing Finance Agency (FHFA): one file with every index, by month and by
quarter, for the country, its divisions, the states and the cities. It needs no key, and it is in the public domain."""

from __future__ import annotations

import hashlib
import io
from typing import NamedTuple

import httpx
import pyarrow as pa
from openlakehouse.pipelines.download import SourceError, ask, client
from pyarrow import csv

FILE = "hpi_master.csv"
# Our name of each column, and that of the FHFA.
COLUMNS = {
    "index_type": "hpi_type",
    "flavor": "hpi_flavor",
    "frequency": "frequency",
    "level": "level",
    "place_name": "place_name",
    "place_id": "place_id",
    "year": "yr",
    "period": "period",
    "index_nsa": "index_nsa",
    "index_sa": "index_sa",
    "note": "note",
}
WHAT = "the file of house prices of the FHFA"


class Edition(NamedTuple):
    digest: str  # of the file, so that the same one is not stored twice
    rows: pa.Table


def read(body: bytes) -> pa.Table:
    """The rows as delivered, as text."""
    try:
        rows = csv.read_csv(
            io.BytesIO(body),
            convert_options=csv.ConvertOptions(
                include_columns=list(COLUMNS.values()),
                column_types={c: pa.string() for c in COLUMNS.values()},
                strings_can_be_null=True,
                null_values=[""],
            ),
        )
    except pa.ArrowKeyError as e:
        raise SourceError(f"{WHAT} has another format: {str(e)[:300]}") from e
    except ValueError as e:  # Arrow's errors are ValueErrors
        raise SourceError(f"{WHAT} cannot be read: {str(e)[:300]}") from e
    return rows.rename_columns(list(COLUMNS))


def fetch(http: httpx.Client, url: str, wait_s: float = 1.0) -> Edition:
    body = ask(http, f"{url}/{FILE}", WHAT, wait_s, follow_redirects=True).content
    return Edition(hashlib.sha256(body).hexdigest(), read(body))


__all__ = ["COLUMNS", "FILE", "Edition", "SourceError", "client", "fetch", "read"]
