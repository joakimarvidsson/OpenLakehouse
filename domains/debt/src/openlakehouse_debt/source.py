"""Download what the US government owes from the Treasury's Fiscal Data service.

Five tables: the debt of each working day since April 1993, the debt at the end of each month by kind of security
since 2001, the average interest on each kind, the interest that each month cost since May 2010, and every auction
of new debt. The newest auctions come from TreasuryDirect, also a service of the Treasury, because Fiscal Data can be
weeks behind. No key is needed. Work of the US government is free of copyright in the United States.
"""

from __future__ import annotations

import json
from collections.abc import Iterator

import httpx
from openlakehouse.pipelines.download import SourceError, client, get_text

FIRST_YEAR = 1993
PAGE = 10_000
# Our name of each table: the Treasury's address of it, and the columns that we read.
DATASETS = {
    "day": (
        "v2/accounting/od/debt_to_penny",
        ("record_date", "debt_held_public_amt", "intragov_hold_amt", "tot_pub_debt_out_amt"),
    ),
    "month": (
        "v1/debt/mspd/mspd_table_1",
        (
            "record_date",
            "security_type_desc",
            "security_class_desc",
            "debt_held_public_mil_amt",
            "intragov_hold_mil_amt",
            "total_mil_amt",
        ),
    ),
    "rate": (
        "v2/accounting/od/avg_interest_rates",
        ("record_date", "security_type_desc", "security_desc", "avg_interest_rate_amt"),
    ),
    "interest": (
        "v2/accounting/od/interest_expense",
        (
            "record_date",
            "expense_catg_desc",
            "expense_group_desc",
            "expense_type_desc",
            "month_expense_amt",
            "fytd_expense_amt",
        ),
    ),
    "auction": (
        "v1/accounting/od/auctions_query",
        (
            "record_date",
            "cusip",
            "auction_date",
            "issue_date",
            "maturity_date",
            "security_type",
            "security_term",
            "original_security_term",
            "inflation_index_security",
            "floating_rate",
            "reopening",
            "offering_amt",
            "total_tendered",
            "total_accepted",
            "comp_accepted",
            "bid_to_cover_ratio",
            "high_investment_rate",
            "high_yield",
            "high_discnt_margin",
            "indirect_bidder_accepted",
            "direct_bidder_accepted",
            "primary_dealer_accepted",
            "soma_accepted",
        ),
    ),
}
# The tables of the budget pipeline (ADR-0150): what the government earns and spends each month since March 2015, and
# the money in its accounts on each working day since October 2005.
BUDGET = {
    "budget": (
        "v1/accounting/mts/mts_table_9",
        (
            "record_date",
            "line_code_nbr",
            "classification_desc",
            "record_type_cd",
            "data_type_cd",
            "current_month_rcpt_outly_amt",
            "current_fytd_rcpt_outly_amt",
        ),
    ),
    "cash": (
        "v1/accounting/dts/operating_cash_balance",
        ("record_date", "account_type", "close_today_bal", "open_today_bal"),
    ),
}
# The table of the pipeline on daily money (ADR-0251): each line of the Daily Treasury Statement since October 2005.
FLOWS = {
    "flows": (
        "v1/accounting/dts/deposits_withdrawals_operating_cash",
        (
            "record_date",
            "account_type",
            "transaction_type",
            "transaction_catg",
            "transaction_catg_desc",
            "transaction_today_amt",
            "src_line_nbr",
        ),
    ),
}
Tables = dict[str, tuple[str, tuple[str, ...]]]
# What the service sorts by. Only columns that are asked for, or it answers 404.
ORDER = {
    "auction": ("record_date", "auction_date", "cusip"),
    "budget": ("record_date", "line_code_nbr"),
    "cash": ("record_date", "account_type"),
    "flows": ("record_date", "account_type", "src_line_nbr"),
}
# The same columns of an auction at TreasuryDirect.
RECENT_DAYS = 90  # it answers with 250 auctions at most, and there are about 100 in this time
RECENT = {
    "record_date": "issueDate",
    "cusip": "cusip",
    "auction_date": "competitiveAuctionCloseDate",
    "issue_date": "issueDate",
    "maturity_date": "maturityDate",
    "security_type": "securityType",
    "security_term": "securityTerm",
    "original_security_term": "originalSecurityTerm",
    "reopening": "reopening",
    "floating_rate": "floatingRate",
    "offering_amt": "offeringAmount",
    "total_tendered": "grandTotalParRecognized",
    "total_accepted": "grandTotalParAwarded",
    "comp_accepted": "subtotalCompetitiveParAwardedInsideOfOfferingAmount",
    "bid_to_cover_ratio": "bidToCoverRatio",
    "high_investment_rate": "investmentRate",
    "high_yield": "highYield",
    "high_discnt_margin": "highDiscountMargin",
    "indirect_bidder_accepted": "indirectBiddersCompetitiveParAwarded",
    "direct_bidder_accepted": "directBiddersCompetitiveParAwarded",
    "primary_dealer_accepted": "primaryDealersCompetitiveParAwarded",
    "soma_accepted": "somaNoncompetitiveParAwarded",
}
Row = dict[str, str]


def parse(text: str, dataset: str, tables: Tables = DATASETS) -> tuple[list[Row], int]:
    """The rows as delivered, and how many pages there are."""
    try:
        answer = json.loads(text)
        rows, pages = answer["data"], int(answer["meta"]["total-pages"])
    except (ValueError, KeyError, TypeError):
        raise SourceError(f"The US Treasury's answer is not its table: {text[:200]!r}") from None
    columns = tables[dataset][1]
    if rows and (missing := set(columns) - set(rows[0])):
        raise SourceError(f"The US Treasury answered without the columns {', '.join(sorted(missing))}")
    return [{c: str(r[c]) for c in columns} for r in rows], pages


def fetch(
    url: str,
    first: dict[str, int],
    transport: httpx.BaseTransport | None = None,
    wait_s: float = 1.0,
    tables: Tables = DATASETS,
) -> Iterator[tuple[str, list[Row]]]:
    """Each table from January of its year in ``first`` until now."""
    with client(transport) as http:
        for dataset, (path, columns) in tables.items():
            rows: list[Row] = []
            page = pages = 1
            while page <= pages:
                query = {
                    "fields": ",".join(columns),
                    "filter": f"record_date:gte:{first[dataset]}-01-01",
                    "sort": ",".join(ORDER.get(dataset) or [c for c in columns if not c.endswith("_amt")]),
                    "page[size]": str(PAGE),
                    "page[number]": str(page),
                }
                text = get_text(http, f"{url.rstrip('/')}/{path}", query, "The US Treasury", wait_s)
                found, pages = parse(text, dataset, tables)
                rows += found
                page += 1
            yield dataset, rows


def parse_recent(text: str) -> list[Row]:
    """Auctions of TreasuryDirect with the names of Fiscal Data. The values stay as they are, but for an empty one,
    which is "null", and the time after a date, which is always midnight."""
    try:
        rows = json.loads(text)
        if not isinstance(rows, list):
            raise TypeError
        if missing := {name for r in rows for name in RECENT.values()} - {name for r in rows for name in r}:
            raise SourceError(f"TreasuryDirect answered without {', '.join(sorted(missing))}")
        return [
            {
                **{c: str(r.get(name) or "null").removesuffix("T00:00:00") for c, name in RECENT.items()},
                "inflation_index_security": "Yes" if r["type"] == "TIPS" else "No",
            }
            for r in rows
        ]
    except (ValueError, KeyError, TypeError, AttributeError):
        raise SourceError(f"TreasuryDirect's answer is not its list of auctions: {text[:200]!r}") from None


def fetch_recent(url: str, transport: httpx.BaseTransport | None = None, wait_s: float = 1.0) -> list[Row]:
    """The auctions of the last 90 days."""
    query = {"format": "json", "days": str(RECENT_DAYS)}
    with client(transport) as http:
        return parse_recent(get_text(http, f"{url.rstrip('/')}/securities/auctioned", query, "TreasuryDirect", wait_s))
