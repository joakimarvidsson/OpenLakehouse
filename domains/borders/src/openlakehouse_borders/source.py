"""Download the border crossings of the Bureau of Transportation Statistics (BTS): one table, without a key.

The Bureau adds a month at a time and corrects older ones, so all of it is read, but only when it changed."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import NamedTuple

import duckdb
import httpx
import pyarrow as pa
from openlakehouse.pipelines.download import SourceError, ask

WHO = "the border crossings of the Bureau of Transportation Statistics"
COLUMNS = ("port_name", "state", "port_code", "border", "date", "measure", "value", "latitude", "longitude")
# Socrata sends 1,000 rows if it is not asked for more. There were 277,772 at the end of 2026.
LIMIT = 5_000_000


class Loaded(NamedTuple):
    version: str  # when it was changed
    rows: pa.Table


def load(http: httpx.Client, url: str, known: str | None = None, wait_s: float = 1.0) -> Loaded | None:
    """All rows as text, or nothing when they are still those of the ``known`` version."""
    r = ask(
        http,
        f"{url}?$select={','.join(COLUMNS)}&$limit={LIMIT}&$order=:id",
        WHO,
        wait_s,
        (200, 304),
        follow_redirects=True,
        headers={"If-Modified-Since": known} if known else None,
    )
    version = r.headers.get("last-modified", "")
    if r.status_code == 304 or (known and known == version):
        return None
    columns = ", ".join(f"nullif(trim({c}), '') AS {c}" for c in COLUMNS)
    try:
        with tempfile.TemporaryDirectory() as folder:
            saved = Path(folder) / "file.csv"
            saved.write_bytes(r.content)
            query = f"SELECT {columns} FROM read_csv(?, header = true, all_varchar = true)"  # noqa: S608
            rows = duckdb.connect().sql(query, params=[str(saved)]).to_arrow_table()
    except duckdb.Error as e:
        raise SourceError(f"The table of {WHO} has another form than before: {str(e)[:300]}") from e
    if not rows.num_rows:
        raise SourceError(f"The table of {WHO} is empty")
    return Loaded(version, rows)
