"""Download three files of the Treasury International Capital (TIC) system: American securities that foreigners hold,
foreign securities that Americans hold, and US government debt that foreigners hold, each by country and month.

They need no key, and they are in the public domain."""

from __future__ import annotations

import hashlib
import re
from typing import NamedTuple

import httpx
import pyarrow as pa
from openlakehouse.pipelines.download import SourceError, ask, client

FILES = {"us_securities": "slt_table1.txt", "foreign_securities": "slt_table2.txt", "us_treasuries": "slt_table3.txt"}
KEY = ["country", "country_code", "date"]
COLUMNS = [*KEY, "measure", "value"]


class Edition(NamedTuple):
    digest: str  # of the file, so that the same one is not stored twice
    rows: pa.Table


def read(body: bytes, name: str) -> pa.Table:
    """One row for each value as delivered, as text. The file has titles above the table and notes below it, and the
    last of its lines of column names has the names that do not change."""
    lines = [line.split("\t") for line in body.decode("latin-1").splitlines()]
    start = next((i for i, cells in enumerate(lines) if cells[:3] == KEY), None)
    if start is None or not all(re.fullmatch(r"[a-z_]+", c) for c in lines[start]):
        raise SourceError(f"the file {name} of the Treasury has another format: {body[:200]!r}")
    measures = lines[start][3:]
    out: dict[str, list[str]] = {c: [] for c in COLUMNS}
    for cells in lines[start + 1 :]:
        if len(cells) < 4 or not cells[1].strip():  # a note
            continue
        if len(cells) != len(lines[start]):
            raise SourceError(f"the file {name} of the Treasury has a line with {len(cells)} columns: {cells[:3]}")
        for measure, value in zip(measures, cells[3:], strict=True):
            for column, text in zip(COLUMNS, (*cells[:3], measure, value), strict=True):
                out[column].append(text.strip())
    return pa.table(out, schema=pa.schema([(c, pa.string()) for c in COLUMNS]))


def fetch(http: httpx.Client, url: str, name: str, wait_s: float = 1.0) -> Edition:
    body = ask(http, f"{url}/{FILES[name]}", f"the file {name} of the Treasury", wait_s, follow_redirects=True).content
    return Edition(hashlib.sha256(body).hexdigest(), read(body, name))


__all__ = ["COLUMNS", "FILES", "Edition", "SourceError", "client", "fetch", "read"]
