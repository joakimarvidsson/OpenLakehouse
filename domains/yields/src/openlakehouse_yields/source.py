"""Download daily interest rates from the US Department of the Treasury and the European Central Bank.

The Treasury estimates each working day what a government bond that is sold today would pay in a year, for each time
until it is paid back. The *nominal* rates begin in 1990. The *real* rates, of bonds that rise with consumer prices,
begin in 2003. Each year is one file. Work of the US government is free of copyright in the United States.

The ECB estimates the same for the governments of the euro area since September 6, 2004: for those with the best credit
rating (*euro_aaa*), and for all of them (*euro_all*). It lets anyone use its statistics free of charge, when it is
named as the source and changes to the figures are said.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterator

import httpx
from openlakehouse.pipelines.download import SourceError, client, get_text

# Our name of each kind of rate: the Treasury's, and its first year.
CURVES = {"nominal": ("daily_treasury_yield_curve", 1990), "real": ("daily_treasury_real_yield_curve", 2003)}
# The ECB's name of each group of bonds. PY is the par yield, which is what the Treasury publishes too.
EURO_CURVES = {"euro_aaa": "G_N_A", "euro_all": "G_N_C"}
EURO_MATURITIES = ("3M", "6M", "1Y", "2Y", "3Y", "5Y", "7Y", "10Y", "15Y", "20Y", "30Y")
EURO_FIRST_YEAR = 2004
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


def parse_euro(text: str, curve: str) -> list[Row]:
    """One row for each day and maturity as delivered."""
    if not text.strip():
        return []
    reader = csv.DictReader(io.StringIO(text))
    if missing := {"DATA_TYPE_FM", "TIME_PERIOD", "OBS_VALUE"} - set(reader.fieldnames or []):
        raise SourceError(f"The ECB answered without the columns {', '.join(sorted(missing))}: {text[:200]!r}")
    return [
        {"curve": curve, "rate_date": r["TIME_PERIOD"], "maturity": r["DATA_TYPE_FM"], "rate": r["OBS_VALUE"] or None}
        for r in reader
    ]


def fetch_euro(
    url: str, first: int, last: int, transport: httpx.BaseTransport | None = None, wait_s: float = 1.0
) -> Iterator[tuple[str, list[Row]]]:
    """The rates of each group of euro area bonds, in one answer for all the years."""
    query = {"startPeriod": f"{first}-01-01", "endPeriod": f"{last}-12-31", "format": "csvdata", "detail": "dataonly"}
    with client(transport) as http:
        for curve, bonds in EURO_CURVES.items():
            series = f"{url.rstrip('/')}/B.U2.EUR.4F.{bonds}.SV_C_YM.{'+'.join(f'PY_{m}' for m in EURO_MATURITIES)}"
            # The ECB answers 404 where it has nothing, such as in the first days of a year.
            yield curve, parse_euro(get_text(http, series, query, "The ECB's data service", wait_s, missing=""), curve)
