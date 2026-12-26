"""Download the euro foreign exchange reference rates from the European Central Bank.

The ECB lets anyone use its statistics free of charge, when it is named as the source and changes to the figures are
said. One rate for each currency and working day, set at about 14:15 Central European Time and published at about 16:00.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
from collections.abc import Iterator

import httpx
from openlakehouse.pipelines.download import SourceError, client, get_text

COLUMNS = ("CURRENCY", "CURRENCY_DENOM", "TIME_PERIOD", "OBS_VALUE", "OBS_STATUS")


def years(start: dt.date, end: dt.date) -> Iterator[tuple[dt.date, dt.date]]:
    while start <= end:
        last = min(end, dt.date(start.year, 12, 31))
        yield start, last
        start = last + dt.timedelta(days=1)


def parse(text: str) -> list[dict[str, str | None]]:
    """The rows as delivered: ``value`` is how much of ``currency`` one euro buys. No text at all: no data."""
    if not text.strip():
        return []
    reader = csv.DictReader(io.StringIO(text))
    missing = [c for c in COLUMNS if c not in (reader.fieldnames or [])]
    if missing:
        raise SourceError(f"The ECB answered without the columns {', '.join(missing)}: {text[:200]!r}")
    return [
        {
            "symbol": f"{r['CURRENCY_DENOM']}{r['CURRENCY']}",
            "date": r["TIME_PERIOD"] or None,
            "value": r["OBS_VALUE"] or None,
            "status": r["OBS_STATUS"] or None,
            "currency": r["CURRENCY"] or None,
        }
        for r in reader
    ]


def fetch(
    url: str,
    currencies: list[str],
    start: dt.date,
    end: dt.date,
    transport: httpx.BaseTransport | None = None,
    wait_s: float = 1.0,
) -> Iterator[list[dict[str, str | None]]]:
    """The rates of ``currencies`` from ``start`` to ``end``, one request for each calendar year."""
    with client(transport) as http:
        for first, last in years(start, end):
            params = {"startPeriod": first.isoformat(), "endPeriod": last.isoformat(), "format": "csvdata"}
            series = f"{url.rstrip('/')}/D.{'+'.join(currencies)}.EUR.SP00.A"
            yield parse(get_text(http, series, params, "The ECB's data service", wait_s))
