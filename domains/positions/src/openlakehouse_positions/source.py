"""Download the Commitments of Traders from the US Commodity Futures Trading Commission (CFTC).

The report says, for each futures market with 20 or more large traders, how many contracts each kind of trader holds. It
shows the positions of a Tuesday, or of a day close to it, and comes out some days later. Work of the US government is
free of copyright in the United States.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
from collections.abc import Iterator

import httpx
from openlakehouse.pipelines.download import SourceError, client, get_text

# Our name of each column, and the CFTC's. "postions" is how the CFTC spells it.
COLUMNS = {
    "market_code": "cftc_contract_market_code",
    "report_date": "report_date_as_yyyy_mm_dd",
    "market_and_exchange": "market_and_exchange_names",
    "commodity": "commodity_name",
    "subgroup": "commodity_subgroup_name",
    "group_name": "commodity_group_name",
    "contract_units": "contract_units",
    "open_interest": "open_interest_all",
    "noncommercial_long": "noncomm_positions_long_all",
    "noncommercial_short": "noncomm_positions_short_all",
    "noncommercial_spread": "noncomm_postions_spread_all",
    "commercial_long": "comm_positions_long_all",
    "commercial_short": "comm_positions_short_all",
    "small_long": "nonrept_positions_long_all",
    "small_short": "nonrept_positions_short_all",
    "traders": "traders_tot_all",
}
PAGE = 50_000
Row = dict[str, str | None]


def years(start: dt.date, end: dt.date) -> Iterator[tuple[dt.date, dt.date]]:
    while start <= end:
        last = min(end, dt.date(start.year, 12, 31))
        yield start, last
        start = last + dt.timedelta(days=1)


def parse(text: str) -> list[Row]:
    """The rows as delivered, under our names of the columns."""
    reader = csv.DictReader(io.StringIO(text))
    missing = [c for c in COLUMNS.values() if c not in (reader.fieldnames or [])]
    if missing:
        raise SourceError(f"The CFTC answered without the columns {', '.join(missing)}: {text[:200]!r}")
    return [{ours: r[theirs] or None for ours, theirs in COLUMNS.items()} for r in reader]


def fetch(
    url: str, start: dt.date, end: dt.date, transport: httpx.BaseTransport | None = None, wait_s: float = 1.0
) -> Iterator[list[Row]]:
    """Every market from ``start`` to ``end``, one calendar year at a time, and a year in pages when it is long."""
    with client(transport) as http:
        for first, last in years(start, end):
            offset = 0
            while True:
                query = {
                    "$select": ",".join(COLUMNS.values()),
                    "$where": f"report_date_as_yyyy_mm_dd between '{first}' and '{last}'",
                    "$order": "report_date_as_yyyy_mm_dd,cftc_contract_market_code",
                    "$limit": str(PAGE),
                    "$offset": str(offset),
                }
                rows = parse(get_text(http, url, query, "The CFTC's reporting service", wait_s))
                yield rows
                offset += len(rows)
                if len(rows) < PAGE:
                    break
