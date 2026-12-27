"""Download the National Average Drug Acquisition Cost (NADAC) from the open data site of US Medicaid: public domain,
without a key.

Each year is one file with the price list of every week. A price stays in the lists until the next survey changes it,
so the last list of each month is kept, and the others are not."""

from __future__ import annotations

import re
import tempfile
from pathlib import Path
from typing import NamedTuple

import duckdb
import httpx
import pyarrow as pa
from openlakehouse.pipelines.download import SourceError, ask, client

WHO = "the open data site of Medicaid"
CATALOGUE = "api/1/metastore/schemas/dataset/items"
TITLE = re.compile(r"^NADAC \(National Average Drug Acquisition Cost\) (\d{4})$")
# As they are called in the files, in small letters and with _ between words: the headers changed over the years.
COLUMNS = (
    "ndc_description",
    "ndc",
    "nadac_per_unit",
    "effective_date",
    "pricing_unit",
    "otc",
    "explanation_code",
    "classification_for_rate_setting",
    "corresponding_generic_drug_nadac_per_unit",
    "as_of_date",
)
_DAY = "strptime(as_of_date, '%m/%d/%Y')"


class File(NamedTuple):
    year: int
    path: str  # it has the day of the newest list in it, so a new one means new prices


def files(http: httpx.Client, url: str, wait_s: float = 1.0) -> list[File]:
    """The file of each year, the oldest first."""
    found = {}
    try:
        for entry in ask(http, f"{url}/{CATALOGUE}", f"the catalogue of {WHO}", wait_s, follow_redirects=True).json():
            if not (m := TITLE.match(str(entry.get("title")))):
                continue
            for part in entry.get("distribution") or ():
                link = str((part.get("data") or part).get("downloadURL") or "")
                if link.lower().endswith(".csv"):
                    found[int(m[1])] = File(int(m[1]), httpx.URL(link).raw_path.decode())
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise SourceError(f"The catalogue of {WHO} has another format: {type(e).__name__} {str(e)[:200]}") from e
    if not found:
        raise SourceError(f"The catalogue of {WHO} has no yearly price lists")
    return [found[year] for year in sorted(found)]


def rows(http: httpx.Client, url: str, file: File, wait_s: float = 1.0) -> pa.Table:
    """The last price list of each month as text."""
    what = f"the price lists of {file.year} of {WHO}"
    body = ask(http, url + file.path, what, wait_s, follow_redirects=True).content
    with tempfile.TemporaryDirectory() as folder:
        saved = Path(folder) / "file.csv"
        saved.write_bytes(body)
        con = duckdb.connect()
        try:
            con.execute(
                "CREATE TEMP TABLE file AS SELECT * FROM read_csv(?, all_varchar = true, header = true, delim = ',', "
                "quote = '\"', escape = '\"', normalize_names = true)",
                [str(saved)],
            )
            return con.sql(
                f"SELECT {', '.join(COLUMNS)} FROM file QUALIFY {_DAY} = max({_DAY}) "  # noqa: S608
                f"OVER (PARTITION BY date_trunc('month', {_DAY}))"
            ).to_arrow_table()
        except duckdb.Error as e:
            raise SourceError(f"T{what[1:]} have another format: {str(e)[:300]}") from e


__all__ = ["COLUMNS", "File", "SourceError", "client", "files", "rows"]
