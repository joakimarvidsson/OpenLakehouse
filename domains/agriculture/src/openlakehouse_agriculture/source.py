"""Download "Production, Supply and Distribution" (PSD) of the US Department of Agriculture: one zipped file with all
goods, countries and years. It comes out once a month. Work of the US government is free of copyright in the United
States.
"""

from __future__ import annotations

import hashlib
import io
import tempfile
import zipfile
from pathlib import Path
from typing import NamedTuple

import duckdb
import httpx
import pyarrow as pa
from openlakehouse.pipelines.download import SourceError, ask, client

SERVICE = "The US Department of Agriculture's file of farm goods"
MAX_BYTES = 2_000_000_000
# Our name of each column, and the USDA's.
COLUMNS = {
    "product_code": "Commodity_Code",
    "product": "Commodity_Description",
    "country_code": "Country_Code",
    "country": "Country_Name",
    "market_year": "Market_Year",
    "updated_year": "Calendar_Year",
    "updated_month": "Month",
    "attribute_code": "Attribute_ID",
    "attribute": "Attribute_Description",
    "unit": "Unit_Description",
    "value": "Value",
}


class Edition(NamedTuple):
    digest: str  # of the file, so that the same one is not stored twice
    rows: pa.Table


def read(body: bytes, from_year: int) -> pa.Table:
    """The rows as delivered, as text, from ``from_year`` on."""
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "psd.csv"
        try:
            with zipfile.ZipFile(io.BytesIO(body)) as z:
                member = next(m for m in z.infolist() if m.filename.lower().endswith(".csv"))
                if member.file_size > MAX_BYTES:
                    raise SourceError(f"{SERVICE} is larger than expected: {member.file_size:,} bytes")
                with z.open(member) as packed, path.open("wb") as out:
                    while chunk := packed.read(1 << 20):
                        out.write(chunk)
        except (zipfile.BadZipFile, StopIteration) as e:
            raise SourceError(f"{SERVICE} is not the zipped file that this pipeline knows") from e
        con = duckdb.connect()
        rel = con.sql("SELECT * FROM read_csv($path, all_varchar = true, header = true)", params={"path": str(path)})
        missing = [c for c in COLUMNS.values() if c not in rel.columns]
        if missing:
            raise SourceError(f"{SERVICE} has no columns {', '.join(missing)} any more")
        chosen = ", ".join(f'"{theirs}" AS {ours}' for ours, theirs in COLUMNS.items())
        # A year that cannot be read is kept: Silver sets it aside.
        return rel.query(
            "psd", f'SELECT {chosen} FROM psd WHERE coalesce(try_cast("Market_Year" AS INTEGER), 9999) >= {from_year}'
        ).to_arrow_table()


def fetch(url: str, from_year: int, transport: httpx.BaseTransport | None = None, wait_s: float = 1.0) -> Edition:
    with client(transport) as http:
        body = ask(http, url, SERVICE, wait_s, follow_redirects=True).content
    return Edition(hashlib.sha256(body).hexdigest(), read(body, from_year))
