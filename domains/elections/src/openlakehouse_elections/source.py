"""Download the money in the election campaigns of the USA, from the files of the Federal Election Commission (FEC):
works of the US government, without a key.

There is a set of files for each cycle, the two years up to an election. The law forbids to use the names and addresses
of private donors for sales, so the file with their gifts is not loaded at all, and from the other files the columns
with treasurers, addresses, employers and people who were paid are left out before anything is stored."""

from __future__ import annotations

import codecs
import hashlib
import io
import shutil
import tempfile
import zipfile
from pathlib import Path
from typing import NamedTuple

import duckdb
import httpx
import pyarrow as pa
from openlakehouse.pipelines.download import SourceError, ask, client

FIRST_CYCLE = 2008  # older files have other codes
WHO = "the Federal Election Commission"
FALSE_FILINGS = "false_filings"


def _older_text(e: UnicodeError) -> tuple[str, int]:
    """The files are UTF-8 with some lines of older text, where each byte is a character."""
    if not isinstance(e, UnicodeDecodeError):
        raise e
    return e.object[e.start : e.end].decode("latin-1"), e.end


codecs.register_error("older_text", _older_text)


class Kind(NamedTuple):
    path: str  # {cycle} is the year, {yy} its last two digits
    columns: str  # all columns in the order of the file, which has no header
    kept: str


KINDS: dict[str, Kind] = {
    "candidate_money": Kind(
        "{cycle}/weball{yy}.zip",
        "cand_id cand_name cand_ici pty_cd cand_pty_affiliation ttl_receipts trans_from_auth ttl_disb trans_to_auth "
        "coh_bop coh_cop cand_contrib cand_loans other_loans cand_loan_repay other_loan_repay debts_owed_by "
        "ttl_indiv_contrib cand_office_st cand_office_district spec_election prim_election run_election gen_election "
        "gen_election_percent other_pol_cmte_contrib pol_pty_contrib cvg_end_dt indiv_refunds cmte_refunds",
        "cand_id cand_name cand_ici cand_pty_affiliation ttl_receipts trans_from_auth ttl_disb coh_cop cand_contrib "
        "cand_loans debts_owed_by ttl_indiv_contrib other_pol_cmte_contrib pol_pty_contrib cvg_end_dt",
    ),
    "committee_money": Kind(
        "{cycle}/webk{yy}.zip",
        "cmte_id cmte_nm cmte_tp cmte_dsgn cmte_filing_freq ttl_receipts trans_from_aff indv_contrib "
        "other_pol_cmte_contrib cand_contrib cand_loans ttl_loans_received ttl_disb tranf_to_aff indv_refunds "
        "other_pol_cmte_refunds cand_loan_repay loan_repay coh_bop coh_cop debts_owed_by nonfed_trans_received "
        "contrib_to_other_cmte ind_exp pty_coord_exp nonfed_share_exp cvg_end_dt",
        "cmte_id cmte_nm cmte_tp cmte_dsgn ttl_receipts trans_from_aff indv_contrib other_pol_cmte_contrib "
        "cand_contrib cand_loans ttl_disb coh_cop debts_owed_by contrib_to_other_cmte ind_exp cvg_end_dt",
    ),
    "candidates": Kind(
        "{cycle}/cn{yy}.zip",
        "cand_id cand_name cand_pty_affiliation cand_election_yr cand_office_st cand_office cand_office_district "
        "cand_ici cand_status cand_pcc cand_st1 cand_st2 cand_city cand_st cand_zip",
        "cand_id cand_name cand_pty_affiliation cand_election_yr cand_office_st cand_office cand_office_district "
        "cand_ici cand_status cand_pcc",
    ),
    "committees": Kind(
        "{cycle}/cm{yy}.zip",
        "cmte_id cmte_nm tres_nm cmte_st1 cmte_st2 cmte_city cmte_st cmte_zip cmte_dsgn cmte_tp cmte_pty_affiliation "
        "cmte_filing_freq org_tp connected_org_nm cand_id",
        "cmte_id cmte_nm cmte_st cmte_dsgn cmte_tp cmte_pty_affiliation org_tp connected_org_nm",
    ),
    "support": Kind(
        "{cycle}/pas2{yy}.zip",
        "cmte_id amndt_ind rpt_tp transaction_pgi image_num transaction_tp entity_tp name city state zip_code employer "
        "occupation transaction_dt transaction_amt other_id cand_id tran_id file_num memo_cd memo_text sub_id",
        "cmte_id transaction_tp transaction_dt transaction_amt cand_id memo_cd sub_id",
    ),
    FALSE_FILINGS: Kind(
        "data.fec.gov/FalseFictitiousFilings.csv",
        "committee_id committee_name filed_cmte_tp_desc first_receipt_dt filings_url",
        "committee_id filed_cmte_tp_desc first_receipt_dt",
    ),
}


class Loaded(NamedTuple):
    version: str  # changes when the file does
    rows: pa.Table


def fetch(
    http: httpx.Client, url: str, kind: str, cycle: int, known: str | None, may_lack: bool = False, wait_s: float = 1.0
) -> Loaded | None:
    """One file, or nothing when it is still the one with the version ``known``, or not there yet and ``may_lack``."""
    path = KINDS[kind].path.format(cycle=cycle, yy=f"{cycle % 100:02}")
    r = ask(
        http,
        f"{url}/files/bulk-downloads/{path}",
        f"the file {path} of {WHO}",
        wait_s,
        (200, 304, 404) if may_lack else (200, 304),
        follow_redirects=True,
        headers={"If-None-Match": known} if known else None,
    )
    if r.status_code != 200:
        return None
    version = r.headers.get("etag") or hashlib.sha256(r.content).hexdigest()
    if version == known:
        return None
    try:
        return Loaded(version, _rows(kind, r.content))
    except (zipfile.BadZipFile, duckdb.Error, ValueError) as e:
        raise SourceError(f"The file {path} of {WHO} has another format: {str(e)[:300]}") from e


def _rows(kind: str, body: bytes) -> pa.Table:
    """The kept columns as text."""
    listed = kind == FALSE_FILINGS
    names = KINDS[kind].columns.split()
    with tempfile.TemporaryDirectory() as folder:
        saved = Path(folder) / "file.txt"
        if listed:
            saved.write_text(body.decode("utf-8", "older_text"), encoding="utf-8", newline="")
        else:
            with zipfile.ZipFile(io.BytesIO(body)) as z:
                (name,) = z.namelist()
                with z.open(name) as packed, saved.open("w", encoding="utf-8", newline="") as out:
                    shutil.copyfileobj(codecs.getreader("utf-8")(packed, "older_text"), out, 1 << 20)
        if not saved.stat().st_size:
            raise ValueError("it is empty")
        con = duckdb.connect()
        layout = "delim = ',', quote = '\"', escape = '\"'" if listed else "delim = '|', quote = '', escape = ''"
        return con.sql(
            f"SELECT {', '.join(KINDS[kind].kept.split())} FROM read_csv(?, auto_detect = false, header = {listed}, "  # noqa: S608
            f"{layout}, columns = {dict.fromkeys(names, 'VARCHAR')})",
            params=[str(saved)],
        ).to_arrow_table()


__all__ = ["FALSE_FILINGS", "FIRST_CYCLE", "KINDS", "Kind", "Loaded", "SourceError", "client", "fetch"]
