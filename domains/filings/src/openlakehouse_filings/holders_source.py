"""Download what large investors hold: the SEC's files of the reports on Form 13F, one ZIP for every three months. The
SEC wants to know who asks (``OLH_SEC_CONTACT``)."""

from __future__ import annotations

import datetime as dt
import re
import zipfile
from collections.abc import Collection, Iterator
from pathlib import Path
from typing import IO, NamedTuple

import httpx
import pyarrow as pa
from openlakehouse.pipelines.download import SourceError, ask
from pyarrow import csv

WHAT = "the SEC's reports of large investors"
PAGE = "data-research/sec-markets-data/form-13f-data-sets"
FIRST = dt.date(2013, 5, 1)  # the SEC has files since then
# Only what is used: who signed a report, with a telephone number, stays at the SEC.
REPORT = ("ACCESSION_NUMBER", "FILING_DATE", "SUBMISSIONTYPE", "CIK", "PERIODOFREPORT")
COVER = (
    "ACCESSION_NUMBER",
    "ISAMENDMENT",
    "AMENDMENTNO",
    "AMENDMENTTYPE",
    "FILINGMANAGER_NAME",
    "FILINGMANAGER_CITY",
    "FILINGMANAGER_STATEORCOUNTRY",
    "REPORTTYPE",
)
HOLDING = (
    "ACCESSION_NUMBER",
    "INFOTABLE_SK",
    "NAMEOFISSUER",
    "TITLEOFCLASS",
    "CUSIP",
    "FIGI",
    "VALUE",
    "SSHPRNAMT",
    "SSHPRNAMTTYPE",
    "PUTCALL",
)
# FIGI is there since 2023 only.
OPTIONAL = {"FIGI"}
_LINK = re.compile(r'href="([^"]*/([0-9a-z-]+)_form13f\.zip)"', re.IGNORECASE)
_DAYS = re.compile(r"\d\d[a-z]{3}\d{4}-(\d\d)([a-z]{3})(\d{4})")
_QUARTER = re.compile(r"(\d{4})q([1-4])")
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


class File(NamedTuple):
    name: str  # such as 01sep2026-30nov2026
    until: dt.date  # last day of the reports in it
    url: str


def last_day(name: str) -> dt.date | None:
    if m := _DAYS.fullmatch(name):
        day, month, year = m.groups()
        return dt.date(int(year), _MONTHS.index(month) + 1, int(day)) if month in _MONTHS else None
    if m := _QUARTER.fullmatch(name):
        year, quarter = int(m[1]), int(m[2])
        return dt.date(year + quarter // 4, quarter * 3 % 12 + 1, 1) - dt.timedelta(days=1)
    return None


def listed(
    http: httpx.Client,
    site: str,
    wait_s: float = 1.0,
    page: str = PAGE,
    link_to: re.Pattern[str] = _LINK,
    what: str = WHAT,
) -> list[File]:
    """The files on a page of the SEC, the newest first. Their folder changes now and then, so the page is asked.
    ``link_to`` finds a link and the name of the time in it."""
    url = f"{site.rstrip('/')}/{page}"
    text = ask(http, url, what, wait_s, follow_redirects=True).text
    host = httpx.URL(url).host
    found = {}
    for link, name in link_to.findall(text):
        name, address = name.lower(), httpx.URL(url).join(link)
        # The contact goes to the SEC only, wherever a link leads.
        if (until := last_day(name)) and address.host == host:
            found[name] = File(name, until, str(address))
    if not found:
        raise SourceError(f"{what}: the page {url} names no file")
    return sorted(found.values(), key=lambda f: f.until, reverse=True)


def download(http: httpx.Client, file: File, target: Path, what: str = WHAT) -> None:
    """To a file on the disk: it has about 100 MB."""
    try:
        with http.stream("GET", file.url, follow_redirects=True) as r:
            if r.status_code != 200:
                raise SourceError(f"{what}: {file.name} answered HTTP {r.status_code}")
            with target.open("wb") as out:
                for part in r.iter_bytes(1 << 20):
                    out.write(part)
    except httpx.TransportError as e:
        raise SourceError(f"{what}: {file.name} broke off: {type(e).__name__}") from e
    if not zipfile.is_zipfile(target):
        raise SourceError(f"{what}: {file.name} is not a folder with tables")


def _table(z: zipfile.ZipFile, table: str, what: str) -> IO[bytes]:
    for name in z.namelist():
        if name.rsplit("/", 1)[-1].lower() == f"{table.lower()}.tsv":
            return z.open(name)
    raise SourceError(f"{what}: there is no table {table}")


def read(
    path: Path, table: str, columns: tuple[str, ...], optional: Collection[str] = OPTIONAL, what: str = WHAT
) -> Iterator[pa.Table]:
    """The rows as delivered, as text, in parts: a table has more than three million rows."""
    with zipfile.ZipFile(path) as z:
        with _table(z, table, what) as head:
            delivered = head.readline().decode("utf-8-sig").rstrip("\r\n").split("\t")
        if missing := [c for c in columns if c not in delivered and c not in optional]:
            raise SourceError(f"{what}: the table {table} has no column {', '.join(missing)}")
        there = [c for c in columns if c in delivered]
        with _table(z, table, what) as body:
            try:
                reader = csv.open_csv(
                    body,
                    read_options=csv.ReadOptions(block_size=16 << 20),
                    # Quotation marks are part of a name here.
                    parse_options=csv.ParseOptions(delimiter="\t", quote_char=False),
                    convert_options=csv.ConvertOptions(
                        include_columns=there,
                        column_types={c: pa.string() for c in there},
                        strings_can_be_null=True,
                        null_values=[""],
                    ),
                )
                for batch in reader:
                    part = pa.Table.from_batches([batch])
                    for c in columns:
                        if c not in there:
                            part = part.append_column(c, pa.nulls(part.num_rows, pa.string()))
                    yield part.select(list(columns)).rename_columns([c.lower() for c in columns])
            except ValueError as e:  # Arrow's errors are ValueErrors
                raise SourceError(f"{what}: the table {table} cannot be read: {str(e)[:300]}") from e
