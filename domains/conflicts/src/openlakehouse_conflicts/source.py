"""Download events of organized violence from the Uppsala Conflict Data Program (UCDP): CC BY 4.0, without a key.

One large file has the checked events up to the end of last year. Files with the events of this year, not yet checked
in full, come every month. The columns with headlines of news agencies are never stored."""

from __future__ import annotations

import csv
import io
import re
import tempfile
import zipfile
from importlib.resources import files
from pathlib import Path
from typing import NamedTuple

import duckdb
import httpx
import pyarrow as pa
from openlakehouse.pipelines.download import SourceError, ask, client

WHO = "the Uppsala Conflict Data Program"
COLUMNS = (
    "id year type_of_violence conflict_new_id conflict_name dyad_new_id dyad_name side_a side_b number_of_sources "
    "where_prec where_description adm_1 adm_2 latitude longitude country country_id region event_clarity date_prec "
    "date_start date_end deaths_a deaths_b deaths_civilians deaths_unknown best high low code_status"
).split()
_CHECKED = re.compile(r"ged/ged\d+-csv\.zip")
_MONTHLY = re.compile(r"candidateged/GEDEvent_v[\d_]+\.csv")


class File(NamedTuple):
    path: str
    version: str  # the path, and when it was written
    rank: int  # 0 is the file with the checked events, then the monthly ones, newest first


def newest(http: httpx.Client, url: str, wait_s: float = 1.0) -> list[File]:
    """The files that the page of downloads links to."""
    page = ask(http, f"{url}/", f"the page of downloads of {WHO}", wait_s, follow_redirects=True).text
    checked, monthly = _CHECKED.findall(page), _MONTHLY.findall(page)
    if not checked:
        raise SourceError(f"The page of downloads of {WHO} has no link to the events")
    found = []
    for rank, path in enumerate(dict.fromkeys([checked[0], *monthly])):
        r = ask(http, f"{url}/{path}", f"the file {path} of {WHO}", wait_s, follow_redirects=True, method="HEAD")
        found.append(File(path, f"{path} {r.headers.get('last-modified', '')}".strip(), rank))
    return found


def load(http: httpx.Client, url: str, file: File, wait_s: float = 1.0) -> pa.Table:
    """The rows of a file as text, without the headlines."""
    what = f"the file {file.path} of {WHO}"
    content = ask(http, f"{url}/{file.path}", what, wait_s, follow_redirects=True).content
    with tempfile.TemporaryDirectory() as folder:
        saved = Path(folder) / "events.csv"
        try:
            if file.path.endswith(".zip"):
                with zipfile.ZipFile(io.BytesIO(content)) as z:
                    (name,) = [n for n in z.namelist() if n.lower().endswith(".csv")]
                    with z.open(name) as packed, saved.open("wb") as out:
                        while part := packed.read(1 << 20):
                            out.write(part)
            else:
                saved.write_bytes(content)
            rows = (
                duckdb.connect()
                .execute(
                    f"SELECT {', '.join(COLUMNS)} FROM read_csv(?, all_varchar = true, header = true)",  # noqa: S608
                    [str(saved)],
                )
                .to_arrow_table()
            )
        except (duckdb.Error, ValueError, zipfile.BadZipFile) as e:
            raise SourceError(f"T{what[1:]} has another format: {str(e)[:200]}") from None
    if not rows.num_rows:
        raise SourceError(f"T{what[1:]} is empty")
    return rows


def countries() -> list[dict[str, str]]:
    """Names of UCDP, and name and code of the country in ``gld_countries.dim_country``."""
    return _read("countries.csv")


def provinces() -> list[dict[str, str]]:
    """Provinces of a country of UCDP that are another place in ``gld_countries.dim_country``."""
    return _read("provinces.csv")


def _read(name: str) -> list[dict[str, str]]:
    return list(csv.DictReader((files(__package__) / name).read_text("utf-8").splitlines()))


__all__ = ["COLUMNS", "File", "SourceError", "client", "countries", "load", "newest", "provinces"]
