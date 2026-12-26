"""Ask the exchange Hyperliquid for its public market data: coins, open interest, daily candles and funding rates.

Only the read-only address for information is called. It needs no key and no wallet, and it cannot place orders.
"""

from __future__ import annotations

import datetime as dt
import json
import time
from collections.abc import Callable, Iterator
from typing import Any

import httpx
from openlakehouse.pipelines.download import SourceError, client, get_text

WHAT = "Hyperliquid"
PAGE = 500  # funding rates in one answer
DAY_MS = 86_400_000
Row = dict[str, str | None]


class Pace:
    """The exchange gives each address 1,200 points a minute and tells how many each question costs. Stay below it, so
    that other programs on the same network still get answers."""

    def __init__(self, points: int = 900, sleep: Callable[[float], None] = time.sleep) -> None:
        self.points, self.sleep, self.spent, self.since = points, sleep, 0.0, time.monotonic()

    def before(self, cost: float) -> None:
        passed = time.monotonic() - self.since
        if passed < 60 and self.spent + cost > self.points:
            self.sleep(60 - passed)
            passed = 60
        if passed >= 60:
            self.spent, self.since = 0.0, time.monotonic()
        self.spent += cost


class Exchange:
    def __init__(
        self, url: str, transport: httpx.BaseTransport | None = None, wait_s: float = 1.0, pace: Pace | None = None
    ) -> None:
        self.url, self.wait_s, self.http, self.pace = url, wait_s, client(transport), pace or Pace()

    def __enter__(self) -> Exchange:
        return self

    def __exit__(self, *_: object) -> None:
        self.http.close()

    def _ask(self, question: dict[str, Any], cost: float) -> list[Any]:
        self.pace.before(cost)
        text = get_text(self.http, self.url, {}, WHAT, self.wait_s, question=question)
        try:
            out = json.loads(text)
        except ValueError:
            out = None
        if not isinstance(out, list):
            raise SourceError(f"{WHAT} answered in a format that this pipeline does not know: {text[:200]!r}")
        return out

    def coins(self) -> list[Row]:
        """Every coin that has or had a perpetual future, as it is traded right now."""
        out = self._ask({"type": "metaAndAssetCtxs"}, 20)
        try:
            return [
                {
                    "coin": _text(c["name"]),
                    "size_decimals": _text(c.get("szDecimals")),
                    "max_leverage": _text(c.get("maxLeverage")),
                    "delisted": str(bool(c.get("isDelisted"))).lower(),
                    "volume_usd_24h": _text(now.get("dayNtlVlm")),
                    "open_interest": _text(now["openInterest"]),
                    "mark_price": _text(now.get("markPx")),
                    "oracle_price": _text(now.get("oraclePx")),
                    "funding_rate": _text(now.get("funding")),
                }
                for c, now in zip(out[0]["universe"], out[1], strict=True)
            ]
        except (KeyError, IndexError, TypeError, ValueError, AttributeError) as e:
            raise SourceError(f"{WHAT} described its coins in a format that this pipeline does not know") from e

    def venues(self) -> list[Row]:
        """The next funding rate of every coin here and at other exchanges that have a future on it."""
        out = self._ask({"type": "predictedFundings"}, 20)
        try:
            return [
                {
                    "coin": _text(coin),
                    "venue": _text(venue),
                    "funding_rate": _text(rate["fundingRate"]),
                    "interval_hours": _text(rate.get("fundingIntervalHours")),
                }
                for coin, venues in out
                for venue, rate in venues
                if rate is not None  # that exchange has no future on the coin
            ]
        except (KeyError, TypeError, ValueError, AttributeError) as e:
            raise SourceError(f"{WHAT} described the funding rates in a format that this pipeline does not know") from e

    def candles(self, coin: str, start: dt.date, end: dt.date) -> list[Row]:
        """One row for each whole day in UTC. The days from ``start`` to ``end`` must be over."""
        t0, t1 = day_ms(start), day_ms(end) + DAY_MS - 1
        question = {"coin": coin, "interval": "1d", "startTime": t0, "endTime": t1}
        out = self._ask({"type": "candleSnapshot", "req": question}, 20 + (end - start).days / 60)
        names = {"opened_ms": "t", "open": "o", "high": "h", "low": "l", "close": "c", "volume": "v", "trades": "n"}
        return [
            {"coin": coin, **{ours: _text(r.get(theirs)) for ours, theirs in names.items()}}
            for r in out
            if t0 <= int(r.get("t") or 0) <= t1
        ]

    def funding(self, coin: str, start_ms: int, end_ms: int) -> Iterator[Row]:
        """One row for each hour, in pages."""
        while start_ms <= end_ms:
            question = {"type": "fundingHistory", "coin": coin, "startTime": start_ms, "endTime": end_ms}
            out = self._ask(question, 20 + PAGE / 20)
            for r in out:
                yield {
                    "coin": coin,
                    "time_ms": _text(r.get("time")),
                    "funding_rate": _text(r.get("fundingRate")),
                    "premium": _text(r.get("premium")),
                }
            if len(out) < PAGE:
                return
            newest = int(out[-1]["time"])
            if newest < start_ms:
                raise SourceError(f"{WHAT} answered with funding rates that are older than asked for")
            start_ms = newest + 1


def _text(v: Any) -> str | None:
    return None if v is None or v == "" else str(v)


def day_ms(day: dt.date) -> int:
    return int(dt.datetime(day.year, day.month, day.day, tzinfo=dt.UTC).timestamp() * 1000)
