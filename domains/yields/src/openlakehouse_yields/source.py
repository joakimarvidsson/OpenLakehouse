"""Download daily interest rates from the US Department of the Treasury.

The Treasury estimates each working day what a government bond that is sold today would pay in a year, for each time
until it is paid back. The *nominal* rates begin in 1990. The *real* rates, of bonds that rise with consumer prices,
begin in 2003. Each year is one file. Work of the US government is free of copyright in the United States.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterator

import httpx
from openlakehouse.pipelines.download import SourceError, client, get_text

# Our name of each kind of rate: the Treasury's, and its first year.
CURVES = {"nominal": ("daily_treasury_yield_curve", 1990), "real": ("daily_treasury_real_yield_curve", 2003)}
COLUMNS = ("curve", "rate_date", "maturity", "rate")
FIRST_YEAR = 1990
Row = dict[str, str | None]


def parse(text: str, curve: str) -> list[Row]:
    """One row for each day and column as delivered. An empty cell stays: there was no such bond, or no market."""
    reader = csv.DictReader(io.StringIO(text))
    names = reader.fieldnames or []
    if "Date" not in names or len(names) < 2:
        raise SourceError(f"The US Treasury's answer is not its table of daily rates: {text[:200]!r}")
    return [
        {"curve": curve, "rate_date": r["Date"], "maturity": name, "rate": r[name] or None}
        for r in reader
        for name in names
        if name and name != "Date"
    ]


def fetch(
    url: str, first: int, last: int, transport: httpx.BaseTransport | None = None, wait_s: float = 1.0
) -> Iterator[tuple[str, int, list[Row]]]:
    """The rates of each curve and year. A year that the Treasury does not have gives no rows."""
    with client(transport) as http:
        for curve, (kind, since) in CURVES.items():
            for year in range(max(first, since), last + 1):
                query = {"type": kind, "field_tdr_date_value": str(year), "_format": "csv"}
                text = get_text(http, f"{url}/{year}/all", query, "The US Treasury", wait_s, missing="")
                yield curve, year, parse(text, curve) if text.strip() else []
