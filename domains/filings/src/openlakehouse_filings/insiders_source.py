"""Download what directors, officers and large owners of US companies report about their own trades: the SEC's files of
Forms 3, 4 and 5, one ZIP for each quarter since 2006. The SEC wants to know who asks (``OLH_SEC_CONTACT``)."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import httpx
import pyarrow as pa

from . import holders_source
from .holders_source import File

WHAT = "the SEC's reports of insiders"
PAGE = "data-research/sec-markets-data/insider-transactions-data-sets"
FIRST_YEAR = 2006
# Only what is used. Where a person lives, their signature and their footnotes stay at the SEC.
REPORT = (
    "ACCESSION_NUMBER",
    "FILING_DATE",
    "DOCUMENT_TYPE",
    "ISSUERCIK",
    "ISSUERNAME",
    "ISSUERTRADINGSYMBOL",
    "AFF10B5ONE",
)
OWNER = ("ACCESSION_NUMBER", "RPTOWNERCIK", "RPTOWNERNAME", "RPTOWNER_RELATIONSHIP", "RPTOWNER_TITLE")
TRADE = (
    "ACCESSION_NUMBER",
    "NONDERIV_TRANS_SK",
    "SECURITY_TITLE",
    "TRANS_DATE",
    "TRANS_CODE",
    "TRANS_TIMELINESS",
    "TRANS_SHARES",
    "TRANS_PRICEPERSHARE",
    "TRANS_ACQUIRED_DISP_CD",
    "SHRS_OWND_FOLWNG_TRANS",
    "DIRECT_INDIRECT_OWNERSHIP",
)
OPTIONAL = {"AFF10B5ONE"}  # asked on the form since April 2023
TABLES = {"SUBMISSION": REPORT, "REPORTINGOWNER": OWNER, "NONDERIV_TRANS": TRADE}
_LINK = re.compile(r'href="([^"]*/(\d{4}q[1-4])_form345\.zip)"', re.IGNORECASE)


def listed(http: httpx.Client, site: str, wait_s: float = 1.0) -> list[File]:
    return holders_source.listed(http, site, wait_s, PAGE, _LINK, WHAT)


def download(http: httpx.Client, file: File, target: Path) -> None:
    holders_source.download(http, file, target, WHAT)


def read(path: Path, table: str) -> Iterator[pa.Table]:
    return holders_source.read(path, table, TABLES[table], OPTIONAL, WHAT)
