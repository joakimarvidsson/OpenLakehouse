"""Download the loans that the US Small Business Administration (SBA) guaranteed or made with a partner: the files
"7(a) & 504 FOIA" of its open data portal, in the public domain, without a key.

The catalogue of the portal names the files. There are six of 50 to 320 MB, one for each program and about ten fiscal
years, and all of them are published again after each quarter. **Name and address of the borrower are never kept**: many
borrowers are a single person, and nothing here needs to know who."""

from __future__ import annotations

import datetime as dt
import re
import tempfile
import time
from pathlib import Path
from typing import NamedTuple

import duckdb
import httpx
import pyarrow as pa
from openlakehouse.pipelines.download import ATTEMPTS, SourceError, ask, client

CATALOGUE = "data.json"
FILE = re.compile(r"/foia_(7a|504)_fy(\d{4})_(?:fy)?(\d{4}|present)_asof_(\d{6})\.csv$", re.IGNORECASE)
FIRST_YEAR = 1991
LARGEST = 2_000_000_000  # bytes of a file; today 320 million

# Our name of each column, that of the 7(a) files, and that of the 504 files. None: this program does not have it.
COLUMNS: dict[str, tuple[str | None, str | None]] = {
    "as_of": ("AsOfDate", "AsOfDate"),
    "lender_id": ("LocationID", "LocationID"),
    "lender_name": ("BankName", "CDC_Name"),
    "lender_city": ("BankCity", "CDC_City"),
    "lender_state": ("BankState", "CDC_State"),
    "lender_fdic_number": ("BankFDICNumber", None),
    "lender_ncua_number": ("BankNCUANumber", None),
    "partner_name": (None, "ThirdPartyLender_Name"),
    "partner_amount": (None, "ThirdPartyDollars"),
    "amount": ("GrossApproval", "GrossApproval"),
    "guaranteed_amount": ("SBAGuaranteedApproval", None),
    "approval_date": ("ApprovalDate", "ApprovalDate"),
    "fiscal_year": ("ApprovalFY", "ApprovalFY"),
    "first_disbursement_date": ("FirstDisbursementDate", "FirstDisbursementDate"),
    "processing_method": ("ProcessingMethod", "ProcessingMethod"),
    "interest_rate": ("InitialInterestRate", None),
    "interest_kind": ("FixedorVariableInterestInd", None),
    "term_months": ("TermInMonths", "TermInMonths"),
    "naics_code": ("NaicsCode", "NaicsCode"),
    "naics_description": ("NaicsDescription", "NaicsDescription"),
    "franchise_code": ("FranchiseCode", "FranchiseCode"),
    "franchise_name": ("FranchiseName", "FranchiseName"),
    "project_county": ("ProjectCounty", "ProjectCounty"),
    "project_state": ("ProjectState", "ProjectState"),
    "congressional_district": ("CongressionalDistrict", "CongressionalDistrict"),
    "business_type": ("BusinessType", "BusinessType"),
    "business_age": ("BusinessAge", "BusinessAge"),
    "loan_status": ("LoanStatus", "LoanStatus"),
    "paid_in_full_date": ("PaidInFullDate", "PaidInFullDate"),
    "charge_off_date": ("ChargeOffDate", "ChargeOffDate"),
    "charge_off_amount": ("GrossChargeOffAmount", "GrossChargeOffAmount"),
    "revolver": ("RevolverStatus", None),
    "jobs_supported": ("JobsSupported", "JobsSupported"),
    "collateral": ("CollateralInd", "CollateralInd"),
    "sold": ("SoldSecMrktInd", None),
}


class File(NamedTuple):
    part: str  # program and first fiscal year, such as "7a 2020": the same in every edition
    program: str  # "7a" or "504"
    as_of: dt.date
    path: str


def files(http: httpx.Client, url: str, wait_s: float = 1.0) -> list[File]:
    """The newest file of each part. They have to cover every fiscal year since 1991, or this is an error."""
    what = "the catalogue of the Small Business Administration"
    try:
        listed = ask(http, f"{url}/{CATALOGUE}", what, wait_s, follow_redirects=True).json()["dataset"]
        links = {str(d.get("downloadURL") or "") for x in listed for d in x.get("distribution") or ()}
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise SourceError(f"{what} has another format: {type(e).__name__} {str(e)[:200]}") from e
    newest: dict[str, tuple[File, int]] = {}
    for link in sorted(links):
        path = httpx.URL(link).path
        if not (m := FILE.search(path)):
            continue
        program, first, last, day = m.groups()
        try:
            as_of = dt.datetime.strptime(day, "%y%m%d").replace(tzinfo=dt.UTC).date()
        except ValueError as e:
            raise SourceError(f"{what} has a file with an unreadable date: {path}") from e
        file = File(f"{program.lower()} {first}", program.lower(), as_of, path)
        if file.part not in newest or newest[file.part][0].as_of < as_of:
            newest[file.part] = (file, 9999 if last.lower() == "present" else int(last))
    for program in ("7a", "504"):
        expected = FIRST_YEAR
        for file, last_year in sorted((v for v in newest.values() if v[0].program == program), key=lambda v: v[0].part):
            if int(file.part.split()[1]) != expected:
                break
            expected = last_year + 1
        if expected != 10_000:
            raise SourceError(f"{what} has no {program} file for the fiscal years from {expected}")
    return sorted(file for file, _ in newest.values())


def _save(http: httpx.Client, url: str, what: str, target: Path, wait_s: float) -> None:
    """Write the file to disk in pieces: the largest would take 300 MB of memory."""
    problem = ""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            with http.stream("GET", url, follow_redirects=True) as r, target.open("wb") as out:
                if r.status_code == 200:
                    size = 0
                    for piece in r.iter_bytes(1 << 20):
                        size += out.write(piece)
                        if size > LARGEST:
                            raise SourceError(f"{what} is larger than expected")
                    return
                problem = f"HTTP {r.status_code}"
                if r.status_code != 429 and r.status_code < 500:
                    break
        except httpx.TransportError as e:
            problem = f"{type(e).__name__}: {e}"
        if attempt < ATTEMPTS:
            time.sleep(wait_s * 2**attempt)
    raise SourceError(f"{what} at {httpx.URL(url).host} did not answer: {problem}")


def loans(http: httpx.Client, url: str, file: File, wait_s: float = 1.0) -> pa.Table:
    """The loans of a file as text, without the columns about the borrower."""
    what = f"the file {file.path.rsplit('/', 1)[-1]}"
    names = {ours: theirs[file.program == "504"] for ours, theirs in COLUMNS.items()}
    wanted = ", ".join(
        f'"{theirs}" AS {ours}' if theirs else f"NULL::VARCHAR AS {ours}" for ours, theirs in names.items()
    )
    with tempfile.TemporaryDirectory() as folder:
        saved = Path(folder) / "loans.csv"
        _save(http, url + file.path, what, saved, wait_s)
        try:
            return (
                duckdb.connect()
                .sql(
                    f"SELECT {wanted} FROM read_csv(?, all_varchar = true, header = true, delim = ',', quote = '\"', "  # noqa: S608
                    "escape = '\"')",
                    params=[str(saved)],
                )
                .to_arrow_table()
            )
        except duckdb.Error as e:
            raise SourceError(f"{what} has another format: {str(e)[:300]}") from e


__all__ = ["COLUMNS", "File", "SourceError", "client", "files", "loans"]
