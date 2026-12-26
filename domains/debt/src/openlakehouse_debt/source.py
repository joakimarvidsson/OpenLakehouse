"""Download what the US government owes from the Treasury's Fiscal Data service.

Four tables: the debt of each working day since April 1993, the debt at the end of each month by kind of security
since 2001, the average interest on each kind, and the interest that each month cost since May 2010. No key
is needed. Work of the US government is free of copyright in the United States.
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
}
Row = dict[str, str]


def parse(text: str, dataset: str) -> tuple[list[Row], int]:
    """The rows as delivered, and how many pages there are."""
    try:
        answer = json.loads(text)
        rows, pages = answer["data"], int(answer["meta"]["total-pages"])
    except (ValueError, KeyError, TypeError):
        raise SourceError(f"The US Treasury's answer is not its table of debt: {text[:200]!r}") from None
    columns = DATASETS[dataset][1]
    if rows and (missing := set(columns) - set(rows[0])):
        raise SourceError(f"The US Treasury answered without the columns {', '.join(sorted(missing))}")
    return [{c: str(r[c]) for c in columns} for r in rows], pages


def fetch(
    url: str, first: dict[str, int], transport: httpx.BaseTransport | None = None, wait_s: float = 1.0
) -> Iterator[tuple[str, list[Row]]]:
    """Each table from January of its year in ``first`` until now."""
    with client(transport) as http:
        for dataset, (path, columns) in DATASETS.items():
            rows: list[Row] = []
            page = pages = 1
            while page <= pages:
                query = {
                    "fields": ",".join(columns),
                    "filter": f"record_date:gte:{first[dataset]}-01-01",
                    "sort": ",".join(
                        c for c in columns if not c.endswith("_amt")
                    ),  # only by columns that are asked for
                    "page[size]": str(PAGE),
                    "page[number]": str(page),
                }
                text = get_text(http, f"{url.rstrip('/')}/{path}", query, "The US Treasury", wait_s)
                found, pages = parse(text, dataset)
                rows += found
                page += 1
            yield dataset, rows
