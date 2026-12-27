"""Download the list of tax-exempt organizations of the Internal Revenue Service: public domain, without a key.

Four files together have every organization once. The IRS writes them new every month. Who takes the mail for an
organization and the street are often those of a private person, so these two columns are never stored."""

from __future__ import annotations

import csv
import tempfile
from importlib.resources import files
from pathlib import Path
from typing import NamedTuple

import duckdb
import httpx
import pyarrow as pa
from openlakehouse.pipelines.download import SourceError, ask, client

FILES = ("eo1.csv", "eo2.csv", "eo3.csv", "eo4.csv")
WHO = "the Internal Revenue Service"
PRIVATE = ("ico", "street")  # in care of, and the street
COLUMNS = (
    "ein name city state zip group subsection affiliation classification ruling deductibility foundation activity "
    "organization status tax_period asset_cd income_cd filing_req_cd pf_filing_req_cd acct_pd asset_amt income_amt "
    "revenue_amt ntee_cd sort_name"
).split()


class File(NamedTuple):
    name: str
    version: str  # the name, and when the IRS wrote it


def newest(http: httpx.Client, url: str, wait_s: float = 1.0) -> list[File]:
    """The files, and when each was written."""
    found = []
    for name in FILES:
        r = ask(http, f"{url}/{name}", f"the file {name} of {WHO}", wait_s, follow_redirects=True, method="HEAD")
        found.append(File(name, f"{name} {r.headers.get('last-modified', '')}".strip()))
    return found


def load(http: httpx.Client, url: str, file: File, wait_s: float = 1.0) -> pa.Table:
    """The rows of a file as text, without the private columns."""
    what = f"the file {file.name} of {WHO}"
    content = ask(http, f"{url}/{file.name}", what, wait_s, follow_redirects=True).content
    with tempfile.TemporaryDirectory() as folder:
        saved = Path(folder) / file.name
        saved.write_bytes(content)
        try:
            rows = (
                duckdb.connect()
                .execute(
                    f"SELECT {', '.join(f'{_quoted(c)} AS {_quoted(c)}' for c in COLUMNS)} "  # noqa: S608
                    "FROM read_csv(?, all_varchar = true, header = true, quote = '\"', strict_mode = false, "
                    "null_padding = false)",
                    [str(saved)],
                )
                .to_arrow_table()
            )
        except (duckdb.Error, ValueError) as e:
            raise SourceError(f"{what[0].upper()}{what[1:]} has another format: {str(e)[:200]}") from None
    if not rows.num_rows:
        raise SourceError(f"{what[0].upper()}{what[1:]} is empty")
    return rows


def _quoted(column: str) -> str:
    return f'"{column}"'


def activities() -> list[dict[str, str]]:
    """The National Taxonomy of Exempt Entities, as the IRS prints it in its guide to these files."""
    text = (files(__package__) / "activities.csv").read_text("utf-8")
    return list(csv.DictReader(text.splitlines()))


__all__ = ["COLUMNS", "FILES", "PRIVATE", "File", "SourceError", "activities", "client", "load", "newest"]
