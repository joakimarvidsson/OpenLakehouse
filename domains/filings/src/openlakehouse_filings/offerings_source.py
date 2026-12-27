"""Download who raises money without a public offering in the USA: the SEC's files of the notices on Form D, one ZIP for
each quarter since 2008. The SEC wants to know who asks (``OLH_SEC_CONTACT``)."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import httpx
import pyarrow as pa

from . import holders_source
from .holders_source import File

WHAT = "the SEC's notices of private offerings"
PAGE = "data-research/sec-markets-data/form-d-data-sets"
FIRST_YEAR = 2008
# Only what is used. The files also have tables of the people behind an offering, who signed it and who sells it, and
# the street and telephone number of each company. All of that stays at the SEC.
REPORT = ("ACCESSIONNUMBER", "FILE_NUM", "FILING_DATE", "SUBMISSIONTYPE", "TESTORLIVE")
ISSUER = (
    "ACCESSIONNUMBER",
    "IS_PRIMARYISSUER_FLAG",
    "CIK",
    "ENTITYNAME",
    "CITY",
    "STATEORCOUNTRY",
    "ENTITYTYPE",
    "YEAROFINC_VALUE_ENTERED",
)
OFFERING = (
    "ACCESSIONNUMBER",
    "INDUSTRYGROUPTYPE",
    "INVESTMENTFUNDTYPE",
    "REVENUERANGE",
    "FEDERALEXEMPTIONS_ITEMS_LIST",
    "SALE_DATE",
    "ISEQUITYTYPE",
    "ISDEBTTYPE",
    "ISOPTIONTOACQUIRETYPE",
    "ISPOOLEDINVESTMENTFUNDTYPE",
    "ISBUSINESSCOMBINATIONTRANS",
    "MINIMUMINVESTMENTACCEPTED",
    "TOTALOFFERINGAMOUNT",
    "TOTALAMOUNTSOLD",
    "TOTALNUMBERALREADYINVESTED",
    "SALESCOMM_DOLLARAMOUNT",
)
TABLES = {"FORMDSUBMISSION": REPORT, "ISSUERS": ISSUER, "OFFERING": OFFERING}
_LINK = re.compile(r'href="([^"]*/(\d{4}q[1-4])_d(?:_\d+)?\.zip)"', re.IGNORECASE)


def listed(http: httpx.Client, site: str, wait_s: float = 1.0) -> list[File]:
    return holders_source.listed(http, site, wait_s, PAGE, _LINK, WHAT)


def download(http: httpx.Client, file: File, target: Path) -> None:
    holders_source.download(http, file, target, WHAT)


def read(path: Path, table: str) -> Iterator[pa.Table]:
    return holders_source.read(path, table, TABLES[table], (), WHAT)
