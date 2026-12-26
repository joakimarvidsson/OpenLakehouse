"""Download the emissions of all countries: one file that Our World in Data puts together from the Global Carbon Budget
and from Jones et al., both under CC BY 4.0. It needs no key."""

from __future__ import annotations

import hashlib
import io
from typing import NamedTuple

import httpx
import pyarrow as pa
from openlakehouse.pipelines.download import SourceError, ask, client
from pyarrow import csv

FILE = "owid-co2-data.csv"
WHAT = "the file of emissions of Our World in Data"
# Only what comes from the two sources above, and the people. The file also has figures of energy (Energy Institute) and
# output (Maddison Project) with other terms: they are not stored.
COLUMNS = (
    "country",
    "year",
    "iso_code",
    "population",
    "co2",
    "coal_co2",
    "oil_co2",
    "gas_co2",
    "cement_co2",
    "flaring_co2",
    "other_industry_co2",
    "land_use_change_co2",
    "consumption_co2",
    "cumulative_co2",
    "total_ghg",
    "methane",
    "nitrous_oxide",
    "temperature_change_from_ghg",
)


class Edition(NamedTuple):
    digest: str  # of the file, so that the same one is not stored twice
    rows: pa.Table


def read(body: bytes) -> pa.Table:
    """The rows as delivered, as text."""
    try:
        return csv.read_csv(
            io.BytesIO(body),
            convert_options=csv.ConvertOptions(
                include_columns=list(COLUMNS),
                column_types={c: pa.string() for c in COLUMNS},
                strings_can_be_null=True,
                null_values=[""],
            ),
        )
    except pa.ArrowKeyError as e:
        raise SourceError(f"{WHAT} has another format: {str(e)[:300]}") from e
    except ValueError as e:  # Arrow's errors are ValueErrors
        raise SourceError(f"{WHAT} cannot be read: {str(e)[:300]}") from e


def fetch(http: httpx.Client, url: str, wait_s: float = 1.0) -> Edition:
    body = ask(http, f"{url}/{FILE}", WHAT, wait_s, follow_redirects=True).content
    return Edition(hashlib.sha256(body).hexdigest(), read(body))


__all__ = ["COLUMNS", "FILE", "Edition", "SourceError", "client", "fetch", "read"]
