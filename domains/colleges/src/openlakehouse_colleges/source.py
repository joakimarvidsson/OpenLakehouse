"""Download what the US Department of Education publishes about each college: the raw data of its College Scorecard, a
work of the US government, without a key.

One archive of about 560 MB has a file for each school year since 1996, a file with the newest figure of each kind, and
a file of what colleges teach. Its name has a date in it, so the address comes from the page that links to it."""

from __future__ import annotations

import csv
import io
import re
import tempfile
import time
import zipfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, NamedTuple

import duckdb
import httpx
import pyarrow as pa
from openlakehouse.pipelines.download import ATTEMPTS, SourceError, ask, client

FIRST_YEAR = 1996
WHO = "the College Scorecard"
LINK = re.compile(
    r"""href=["']([^"']*/College_Scorecard_Raw_Data_\d{8}\.zip|College_Scorecard_Raw_Data_\d{8}\.zip)["']"""
)
FILES_HOST = "ed-public-download.scorecard.network"  # The page links to files there. Files of a mirror are next to it.
PAGE_HOST = "collegescorecard.ed.gov"
# What the page linked to on 2026-12-27. The page has answered 403 to a network from which the files can be downloaded.
LAST_KNOWN = "College_Scorecard_Raw_Data_11022026.zip"
YEAR_FILE = re.compile(r"^MERGED(\d{4})_\d{2}_PP\.csv$")
NEWEST, PROGRAMS = "Most-Recent-Cohorts-Institution.csv", "Most-Recent-Cohorts-Field-of-Study.csv"
LARGEST = 3_000_000_000  # bytes of the archive; today 562 million

# Our name of each column, and that of the source
COLLEGE = {
    "college_id": "UNITID",
    "name": "INSTNM",
    "city": "CITY",
    "state": "STABBR",
    "zip": "ZIP",
    "website": "INSTURL",
    "latitude": "LATITUDE",
    "longitude": "LONGITUDE",
    "place": "LOCALE",
    "owner": "CONTROL",
    "main_degree": "PREDDEG",
    "highest_degree": "HIGHDEG",
    "main_campus": "MAIN",
    "operating": "CURROPER",
    "hbcu": "HBCU",
    "distance_only": "DISTANCEONLY",
    "students": "UGDS",
    "graduate_students": "GRADS",
    "women": "UGDS_WOMEN",
    "admission": "ADM_RATE",
    "sat": "SAT_AVG",
    "tuition_in_state": "TUITIONFEE_IN",
    "tuition_out_of_state": "TUITIONFEE_OUT",
    "tuition_revenue": "TUITFTE",
    "cost_of_a_year": "COSTT4_A",
    "cost_of_a_program": "COSTT4_P",
    "net_price_public": "NPT4_PUB",
    "net_price_private": "NPT4_PRIV",
    "low_income_public": "NPT41_PUB",
    "low_income_private": "NPT41_PRIV",
    "pell": "PCTPELL",
    "loans": "PCTFLOAN",
    "completion_4": "C150_4",
    "completion_less": "C150_L4",
    "retention_4": "RET_FT4",
    "retention_less": "RET_FTL4",
    "faculty_salary": "AVGFACSAL",
    "endowment": "ENDOWEND",
    "debt": "GRAD_DEBT_MDN",
    "earnings": "MD_EARN_WNE_P10",
}
PROGRAM = {
    "college_id": "UNITID",
    "college_name": "INSTNM",
    "program_code": "CIPCODE",
    "program": "CIPDESC",
    "level": "CREDLEV",
    "awards": "IPEDSCOUNT2",
    "debt": "DEBT_ALL_STGP_EVAL_MDN",
    "monthly_payment": "DEBT_ALL_STGP_EVAL_MDN10YRPAY",
    "earnings_1y": "EARN_MDN_1YR",
    "earnings_4y": "EARN_MDN_4YR",
    "earners_4y": "EARN_COUNT_WNE_4YR",
    "usa_earnings_1y": "EARN_MDN_1YR_NAT",
    "usa_earnings_4y": "EARN_MDN_4YR_NAT",
    "usa_earnings_4y_low": "EARN_P25_4YR_NAT",
    "usa_earnings_4y_high": "EARN_P75_4YR_NAT",
    "usa_earners_4y": "EARN_COUNT_WNE_4YR_NAT",
}


class Edition(NamedTuple):
    version: str  # name of the archive and when it was changed
    archive: zipfile.ZipFile
    years: dict[int, str]  # the file of each school year, by the year in which it begins


def link(
    http: httpx.Client, url: str, wait_s: float = 1.0, stored: str | None = None, say: Callable[[str], Any] = print
) -> str:
    """The address of the newest archive. Only one on the known host or next to the page is followed.

    When the page of the Department itself does not answer, it is the archive of the version ``stored``, or else the one
    that was the newest when this was written."""
    try:
        page = ask(http, url, f"the page of {WHO}", wait_s, follow_redirects=True)
    except SourceError as e:
        if httpx.URL(url).host != PAGE_HOST:
            raise
        name = (stored or LAST_KNOWN).split(" ")[0]
        say(f"{' '.join(str(e).split())[:200]}. Using the archive {name}; there may be a newer one")
        return f"https://{FILES_HOST}/downloads/{name}"
    if not (found := LINK.search(page.text)):
        raise SourceError(f"The page of {WHO} has no link to the raw data")
    target = page.url.join(found[1])
    if target.host != page.url.host and (target.scheme, target.host) != ("https", FILES_HOST):
        raise SourceError(f"The page of {WHO} links to files on another host: {target.host}")
    return str(target)


def _save(http: httpx.Client, url: str, known: str | None, target: Path, wait_s: float) -> str | None:
    """Write the archive to disk in pieces and give its version. Nothing if it is ``known``."""
    name, problem = url.rsplit("/", 1)[-1], ""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            with http.stream("GET", url) as r:
                if r.status_code == 200:
                    version = f"{name} {r.headers.get('last-modified', '')}".strip()
                    if version == known:
                        return None
                    size = 0
                    with target.open("wb") as out:
                        for piece in r.iter_bytes(1 << 20):
                            size += out.write(piece)
                            if size > LARGEST:
                                raise SourceError(f"The archive {name} of {WHO} is larger than expected")
                    return version
                problem = f"HTTP {r.status_code}"
                if r.status_code != 429 and r.status_code < 500:
                    break
        except httpx.TransportError as e:
            problem = f"{type(e).__name__}: {e}"
        if attempt < ATTEMPTS:
            time.sleep(wait_s * 2**attempt)
    raise SourceError(f"The archive {name} of {WHO} at {httpx.URL(url).host} did not answer: {problem}")


@contextmanager
def edition(
    http: httpx.Client,
    url: str,
    known: str | None = None,
    wait_s: float = 1.0,
    stored: str | None = None,
    say: Callable[[str], Any] = print,
) -> Iterator[Edition | None]:
    """The newest archive while the block runs, or nothing when it is still the version ``known``.
    ``stored`` is a version that was loaded before, perhaps not completely."""
    address = link(http, url, wait_s, stored, say)
    with tempfile.TemporaryDirectory() as folder:
        saved = Path(folder) / "colleges.zip"
        version = _save(http, address, known, saved, wait_s)
        if version is None:
            yield None
            return
        try:
            archive = zipfile.ZipFile(saved)
        except zipfile.BadZipFile as e:
            raise SourceError(f"The archive of {WHO} cannot be read: {e}") from e
        with archive:
            names = archive.namelist()
            years = {int(m[1]): name for name in names if (m := YEAR_FILE.match(name))}
            if lost := {NEWEST, PROGRAMS} - set(names):
                raise SourceError(f"The archive of {WHO} lacks {', '.join(sorted(lost))}")
            if not years or sorted(years) != list(range(min(years), max(years) + 1)):
                raise SourceError(f"The archive of {WHO} lacks a year. It has {sorted(years)}")
            yield Edition(version, archive, years)


def read(archive: zipfile.ZipFile, name: str, columns: dict[str, str]) -> pa.Table:
    """The kept columns of a file as text. Words such as NA and PrivacySuppressed stay as they are."""
    with tempfile.TemporaryDirectory() as folder:
        try:
            with archive.open(name) as f:
                header = next(csv.reader(io.TextIOWrapper(f, "utf-8-sig", newline="")))
            if lost := sorted(set(columns.values()) - set(header)):
                raise SourceError(f"The file {name} of {WHO} has another format: it lacks {', '.join(lost)}")
            wanted = ", ".join(f'"{theirs}" AS {ours}' for ours, theirs in columns.items())
            rows = (
                duckdb.connect()
                .sql(
                    f"SELECT {wanted} FROM read_csv(?, header = true, delim = ',', quote = '\"', escape = '\"', "  # noqa: S608
                    "all_varchar = true)",
                    params=[archive.extract(name, folder)],
                )
                .to_arrow_table()
            )
        except (duckdb.Error, zipfile.BadZipFile, UnicodeDecodeError, StopIteration) as e:
            raise SourceError(f"The file {name} of {WHO} cannot be read: {type(e).__name__} {str(e)[:300]}") from e
    if not rows.num_rows:
        raise SourceError(f"The file {name} of {WHO} has no rows")
    return rows


__all__ = [
    "COLLEGE",
    "FIRST_YEAR",
    "NEWEST",
    "PROGRAM",
    "PROGRAMS",
    "Edition",
    "SourceError",
    "client",
    "edition",
    "read",
]
