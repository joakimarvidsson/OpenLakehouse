"""Ask the Federal Deposit Insurance Corporation (FDIC) for the banks that it insures, their figures by quarter, and
every bank that failed since 1934.

It needs no key, and the data is in the public domain. An answer holds 10,000 rows at most and says how many there are,
so a page that is missing is noticed.
"""

from __future__ import annotations

import json
from typing import Any, NamedTuple

import httpx
import pyarrow as pa
from openlakehouse.pipelines.download import SourceError, client, get_text

PAGE = 10_000
MOST = 200_000  # rows of one question; today 27,839
# Our name of each column, and that of the FDIC. Amounts are in thousands of dollars.
FINANCIALS = {
    "bank_id": "CERT",
    "quarter_end": "REPDTE",
    "bank_name": "NAME",
    "city": "CITY",
    "state_code": "STALP",
    "assets": "ASSET",
    "deposits": "DEP",
    "domestic_deposits": "DEPDOM",
    "uninsured_deposits": "DEPUNA",
    "loans": "LNLSGR",
    "bad_loans": "NCLNLS",
    "securities": "SC",
    "held_at_cost": "SCHA",
    "held_at_market": "SCHF",
    "equity": "EQ",
    "equity_pct": "EQV",
    "net_income": "NETINCQ",
    "return_on_assets_pct": "ROAQ",
    "interest_margin_pct": "NIMYQ",
    "employees": "NUMEMP",
    "offices": "OFFDOM",
}
BANKS = {
    "bank_id": "CERT",
    "bank_name": "NAME",
    "active": "ACTIVE",
    "city": "CITY",
    "county": "COUNTY",
    "state_code": "STALP",
    "state_name": "STNAME",
    "latitude": "LATITUDE",
    "longitude": "LONGITUDE",
    "metro_area": "CBSA",
    "fdic_region": "FDICREGN",
    "class": "BKCLASS",
    "regulator": "REGAGNT",
    "specialization": "SPECGRPN",
    "holding_company": "NAMEHCR",
    "opened": "ESTYMD",
    "insured": "INSDATE",
    "closed": "ENDEFYMD",
    "successor": "ULTCERT",
}
FAILURES = {
    "failure_id": "ID",
    "bank_id": "CERT",
    "bank_name": "NAME",
    "city": "CITY",
    "state_code": "PSTALP",
    "failed": "FAILDATE",
    "kind": "RESTYPE",
    "how": "RESTYPE1",
    "acquirer": "BIDNAME",
    "assets": "QBFASSET",
    "deposits": "QBFDEP",
    "loss": "COST",
}


class Answer(NamedTuple):
    edition: str  # name of the FDIC's index: a new one each time that it loads its data again
    total: int
    rows: list[dict[str, Any]]


def _page(http: httpx.Client, url: str, dataset: str, params: dict[str, str], wait_s: float) -> Answer:
    what = f"the {dataset} of the FDIC"
    text = get_text(http, f"{url}/{dataset}", params, what, wait_s)
    try:
        got = json.loads(text)
        return Answer(got["meta"]["index"]["name"], int(got["meta"]["total"]), [r["data"] for r in got["data"]])
    except (ValueError, KeyError, TypeError) as e:
        raise SourceError(f"{what} have another format: {type(e).__name__}: {str(e)[:200]}") from e


def edition(http: httpx.Client, url: str, dataset: str, wait_s: float = 1.0) -> str:
    return _page(http, url, dataset, {"limit": "1"}, wait_s).edition


def newest_quarter(http: httpx.Client, url: str, wait_s: float = 1.0) -> tuple[str, str]:
    """The edition of the figures, and the last quarter that they have, such as 20260930."""
    params = {"limit": "1", "sort_by": "REPDTE", "sort_order": "DESC", "fields": "CERT,REPDTE"}
    got = _page(http, url, "financials", params, wait_s)
    if not got.rows or not str(got.rows[0].get("REPDTE") or "").isdigit():
        raise SourceError("the financials of the FDIC do not say which quarter is the last")
    return got.edition, str(got.rows[0]["REPDTE"])


def fetch(
    http: httpx.Client,
    url: str,
    dataset: str,
    columns: dict[str, str],
    where: str = "",
    wait_s: float = 1.0,
) -> tuple[str, pa.Table]:
    """The edition, and all rows as text, as many as the FDIC says there are."""
    key = columns.get("failed") or columns["bank_id"]  # the FDIC does not sort by the number of a failure
    params = {"limit": str(PAGE), "sort_by": key, "sort_order": "ASC", "fields": ",".join(columns.values())}
    if where:
        params["filters"] = where
    rows: list[dict[str, Any]] = []
    while True:
        got = _page(http, url, dataset, params | {"offset": str(len(rows))}, wait_s)
        rows += got.rows
        if len(rows) >= got.total or not got.rows or len(rows) > MOST:
            break
    if len(rows) != got.total:
        raise SourceError(f"the FDIC has {got.total} {dataset}, and sent {len(rows)}")
    known = {k for r in rows for k in r}
    if rows and (gone := sorted(set(columns.values()) - known)):
        raise SourceError(f"the {dataset} of the FDIC have no {', '.join(gone)} any more")
    text = {
        ours: pa.array([None if r.get(name) is None else str(r[name]) for r in rows], pa.string())
        for ours, name in columns.items()
    }
    return got.edition, pa.table(text)


__all__ = ["BANKS", "FAILURES", "FINANCIALS", "SourceError", "client", "edition", "fetch", "newest_quarter"]
