"""Download Ember's two files of electricity by country: one with every year and one with every month.

They need no key. Ember publishes its data under CC BY 4.0: free for any use when Ember is named and changes are said.
"""

from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path
from typing import NamedTuple

import duckdb
import httpx
import pyarrow as pa
from openlakehouse.pipelines.download import SourceError, ask, client

WHAT = "Ember's file of electricity"
FILES = {"year": "release_generation_yearly_global.csv", "month": "release_generation_monthly_global.csv"}
# Our name of each column, and Ember's. The period has another name in each file, and only years have a capacity.
# Shares and changes are left out: they are calculated here again.
COLUMNS = {
    "area": "Area",
    "iso3": "ISO 3 code",
    "area_type": "Area type",
    "source": "Electricity source",
    "generation_twh": "Generation (TWh)",
    "emissions_mt": "Emissions (MtCO2e)",
    "continent": "Continent",
    "ember_region": "Ember region",
    "eu_member": "EU member",
    "oecd_member": "OECD member",
    "g20_member": "G20 member",
}
ONLY = {
    "year": {"period": "Year", "capacity_gw": "Capacity (GW)"},
    "month": {"period": "Date"},
}
VALUE_COLUMNS = ("frequency", "period", *COLUMNS, "capacity_gw")


class Edition(NamedTuple):
    digest: str  # of the file, so that the same one is not stored twice
    rows: pa.Table


def read(body: bytes, frequency: str) -> pa.Table:
    """The rows as delivered, as text."""
    wanted = {**COLUMNS, **ONLY[frequency]}
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "electricity.csv"
        path.write_bytes(body)
        con = duckdb.connect()
        try:
            rel = con.sql(
                "SELECT * FROM read_csv($path, all_varchar = true, header = true)", params={"path": str(path)}
            )
            missing = [c for c in wanted.values() if c not in rel.columns]
        except duckdb.Error as e:
            raise SourceError(f"{WHAT} by {frequency} cannot be read: {e}") from e
        if missing:
            raise SourceError(f"{WHAT} by {frequency} has no columns {', '.join(missing)} any more")
        chosen = [
            f"'{frequency}' AS frequency",
            *(f'"{wanted[c]}" AS {c}' if c in wanted else f"NULL::VARCHAR AS {c}" for c in VALUE_COLUMNS[1:]),
        ]
        return rel.query("delivered", f"SELECT {', '.join(chosen)} FROM delivered").to_arrow_table()


def fetch(http: httpx.Client, url: str, frequency: str, wait_s: float = 1.0) -> Edition:
    body = ask(http, f"{url}/{FILES[frequency]}", f"{WHAT} by {frequency}", wait_s, follow_redirects=True).content
    return Edition(hashlib.sha256(body).hexdigest(), read(body, frequency))


__all__ = ["FILES", "VALUE_COLUMNS", "SourceError", "client", "fetch", "read"]
