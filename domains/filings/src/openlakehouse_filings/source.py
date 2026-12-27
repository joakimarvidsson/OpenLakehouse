"""Ask the US Securities and Exchange Commission (SEC) for the figures and the details of companies.

A *frame* is one figure of one period for every company that reported it, such as the net income of 2025. The SEC says
that filings are free to access and reuse. It wants programs to name who runs them, and at most 10 requests a second.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterable, Iterator
from typing import Any

import httpx
from openlakehouse.pipelines.download import SourceError, client, get_text

WHAT = "The SEC's data service"
PAUSE_S = 0.2
# Figures of a whole year, and the unit that they are in.
YEARLY = {
    "Revenues": "USD",
    "RevenuesNetOfInterestExpense": "USD",
    "RevenueFromContractWithCustomerExcludingAssessedTax": "USD",
    "RevenueFromContractWithCustomerIncludingAssessedTax": "USD",
    "OperatingIncomeLoss": "USD",
    "NetIncomeLoss": "USD",
    "ProfitLoss": "USD",
    "NetCashProvidedByUsedInOperatingActivities": "USD",
    "ResearchAndDevelopmentExpense": "USD",
    "EarningsPerShareDiluted": "USD-per-shares",
    "PaymentsToAcquirePropertyPlantAndEquipment": "USD",
    "PaymentsToAcquireProductiveAssets": "USD",
    "PaymentsForRepurchaseOfCommonStock": "USD",
    "PaymentsOfDividendsCommonStock": "USD",
    "PaymentsOfOrdinaryDividends": "USD",
    "PaymentsOfDividends": "USD",
    "ShareBasedCompensation": "USD",
}
# Figures of three months. Cash flows are left out: companies report them for the year up to the quarter.
QUARTERLY = {
    c: u
    for c, u in YEARLY.items()
    if not c.startswith("Payments")
    and c not in ("NetCashProvidedByUsedInOperatingActivities", "ShareBasedCompensation")
}
# Figures of a day. A company's year can end in any quarter, so each quarter is asked for.
# The year 2025 of a company can end as late as June 2026, so two quarters of the year after are asked for, too.
AT_YEAR_END = {
    "Assets": "USD",
    "StockholdersEquity": "USD",
    "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest": "USD",
    "CashAndCashEquivalentsAtCarryingValue": "USD",
    "LongTermDebt": "USD",
    "LongTermDebtNoncurrent": "USD",
    "LongTermDebtCurrent": "USD",
    "LongTermDebtAndCapitalLeaseObligations": "USD",
}
_CONTACT = re.compile(r"\S.*\s\S+@\S+\.\S+")


def headers(contact: str | None) -> dict[str, str]:
    contact = (contact or "").strip()
    if not _CONTACT.fullmatch(contact) or not contact.isascii() or not contact.isprintable():
        raise ValueError(
            "The SEC wants to know who runs a program that reads its data. Set OLH_SEC_CONTACT to your name or company "
            'and an e-mail address, such as "Example Ltd data@example.com", and restart'
        )
    return {"User-Agent": contact}


def frames(years: list[int]) -> Iterator[tuple[str, str, str]]:
    for year in years:
        for concept, unit in YEARLY.items():
            yield concept, unit, f"CY{year}"
    quarters = [f"CY{y}Q{q}I" for y in years for q in range(1, 5)] + [f"CY{max(years) + 1}Q{q}I" for q in (1, 2)]
    for quarter in quarters:
        for concept, unit in AT_YEAR_END.items():
            yield concept, unit, quarter


def quarter_frames(years: list[int]) -> Iterator[tuple[str, str, str]]:
    """Financial years can start in the half year before, and the last quarter is calculated from the three others."""
    for quarter in [f"CY{min(years) - 1}Q{q}" for q in (3, 4)] + [f"CY{y}Q{q}" for y in years for q in range(1, 5)]:
        for concept, unit in QUARTERLY.items():
            yield concept, unit, quarter


def _json(text: str, key: str) -> dict[str, Any]:
    try:
        out = json.loads(text)
    except ValueError:
        out = None
    if not isinstance(out, dict) or key not in out:
        raise SourceError(f"{WHAT} answered in a format that this pipeline does not know: {text[:200]!r}")
    return out


def _text(v: Any) -> str | None:
    return None if v is None or v == "" else str(v)


def fetch_figures(
    url: str,
    contact: str | None,
    wanted: Iterable[tuple[str, str, str]],
    transport: httpx.BaseTransport | None = None,
    wait_s: float = 1.0,
    pause_s: float = PAUSE_S,
) -> Iterator[list[dict[str, str | None]]]:
    """The figures of all companies, as text, one frame after the other. A frame that does not exist yet is empty."""
    with client(transport, headers(contact)) as http:
        for concept, unit, frame in wanted:
            address = f"{url.rstrip('/')}/api/xbrl/frames/us-gaap/{concept}/{unit}/{frame}.json"
            rows = _json(get_text(http, address, {}, WHAT, wait_s, missing='{"data": []}'), "data")["data"]
            yield [
                {
                    "concept": concept,
                    "unit": unit,
                    "frame": frame,
                    "cik": _text(r.get("cik")),
                    "entity_name": _text(r.get("entityName")),
                    "loc": _text(r.get("loc")),
                    "accession": _text(r.get("accn")),
                    "period_start": _text(r.get("start")),
                    "period_end": _text(r.get("end")),
                    "value": _text(r.get("val")),
                }
                for r in rows
            ]
            time.sleep(pause_s)


def fetch_companies(
    url: str,
    contact: str | None,
    ciks: list[str],
    transport: httpx.BaseTransport | None = None,
    wait_s: float = 1.0,
    pause_s: float = PAUSE_S,
) -> Iterator[dict[str, str]]:
    """What the SEC knows about each company, as delivered but without the list of its filings."""
    with client(transport, headers(contact)) as http:
        for cik in ciks:
            text = get_text(http, f"{url.rstrip('/')}/submissions/CIK{cik}.json", {}, WHAT, wait_s, missing="")
            if text:
                known = _json(text, "cik")
                yield {"cik": cik, "company": json.dumps({k: v for k, v in known.items() if k != "filings"})}
            time.sleep(pause_s)


# Our name of each column of the list of filings, and the SEC's.
FILING = {
    "accession": "accessionNumber",
    "form": "form",
    "filing_date": "filingDate",
    "report_date": "reportDate",
    "items": "items",
    "document": "primaryDocument",
    "description": "primaryDocDescription",
}


def fetch_filings(
    url: str,
    contact: str | None,
    ciks: list[str],
    transport: httpx.BaseTransport | None = None,
    wait_s: float = 1.0,
    pause_s: float = PAUSE_S,
) -> Iterator[list[dict[str, str | None]]]:
    """What each company filed: the last 1000 filings, or those of the last year if there are more."""
    with client(transport, headers(contact)) as http:
        for cik in ciks:
            text = get_text(http, f"{url.rstrip('/')}/submissions/CIK{cik}.json", {}, WHAT, wait_s, missing="")
            if text:
                try:
                    recent = _json(text, "filings")["filings"]["recent"]
                    rows = list(zip(*(recent[name] for name in FILING.values()), strict=True))
                except (KeyError, TypeError, ValueError):
                    raise SourceError(f"{WHAT} has another list of filings than this pipeline knows") from None
                yield [{"cik": cik, **dict(zip(FILING, map(_text, r), strict=True))} for r in rows]
            time.sleep(pause_s)
