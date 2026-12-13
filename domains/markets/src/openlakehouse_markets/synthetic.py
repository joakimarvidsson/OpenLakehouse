"""Deterministic synthetic daily OHLCV generator.

Used for public tests and demos: no real market data is bundled or redistributed. Prices follow a
geometric Brownian motion per symbol; the calendar is Monday–Friday without exchange holidays
(documented simplification). A small, seeded fraction of rows is deliberately corrupted so the
Silver layer's validation, quarantine and de-duplication logic is exercised:

* exact duplicate rows (re-delivery),
* null close prices,
* negative volumes,
* high < low (swapped fields).

Identical ``(seed, symbols, start, end)`` always yields byte-identical output.
"""

from __future__ import annotations

import datetime as dt
import hashlib

import numpy as np
import pyarrow as pa

SECTORS = ["Technology", "Financials", "Healthcare", "Energy", "Industrials", "Consumer", "Utilities"]

RAW_SCHEMA = pa.schema(
    [
        ("symbol", pa.string()),
        ("date", pa.string()),  # bronze keeps the source representation (ISO string)
        ("open", pa.float64()),
        ("high", pa.float64()),
        ("low", pa.float64()),
        ("close", pa.float64()),
        ("volume", pa.int64()),
        ("currency", pa.string()),
    ]
)


def symbols(n: int) -> list[dict[str, str]]:
    out = []
    for i in range(n):
        code = "".join(chr(ord("A") + (i * 7 + k * 3) % 26) for k in range(3)) + f"{i:02d}"
        out.append(
            {
                "symbol": f"SYN{code}",
                "name": f"Synthetic Corp {i:03d}",
                "sector": SECTORS[i % len(SECTORS)],
                "exchange": "SYNX",
                "currency": "USD",
            }
        )
    return out


def business_days(start: dt.date, end: dt.date) -> list[dt.date]:
    days, d = [], start
    while d <= end:
        if d.weekday() < 5:
            days.append(d)
        d += dt.timedelta(days=1)
    return days


def _symbol_seed(seed: int, symbol: str) -> int:
    return int.from_bytes(hashlib.sha256(f"{seed}:{symbol}".encode()).digest()[:8], "little")


def generate(
    n_symbols: int,
    start: dt.date,
    end: dt.date,
    seed: int = 42,
    corrupt: bool = True,
    history_start: dt.date = dt.date(2020, 1, 1),
) -> pa.Table:
    """Generate OHLCV rows for [start, end].

    Paths start at ``history_start`` so that any date window of the same symbol/seed is consistent
    with every other window (incremental loads line up with full reloads).
    """
    if end < start:
        raise ValueError("end must be >= start")
    all_days = business_days(min(history_start, start), end)
    cols: dict[str, list] = {k: [] for k in RAW_SCHEMA.names}
    for meta in symbols(n_symbols):
        rng = np.random.default_rng(_symbol_seed(seed, meta["symbol"]))
        n = len(all_days)
        mu, sigma = rng.uniform(-0.0002, 0.0006), rng.uniform(0.008, 0.03)
        rets = rng.normal(mu, sigma, n)
        close = rng.uniform(20, 400) * np.exp(np.cumsum(rets))
        open_ = close * np.exp(rng.normal(0, sigma / 3, n))
        high = np.maximum(open_, close) * np.exp(np.abs(rng.normal(0, sigma / 2, n)))
        low = np.minimum(open_, close) * np.exp(-np.abs(rng.normal(0, sigma / 2, n)))
        volume = rng.lognormal(13, 0.6, n).astype(np.int64)
        for i, day in enumerate(all_days):
            if day < start:
                continue
            cols["symbol"].append(meta["symbol"])
            cols["date"].append(day.isoformat())
            cols["open"].append(round(float(open_[i]), 4))
            cols["high"].append(round(float(high[i]), 4))
            cols["low"].append(round(float(low[i]), 4))
            cols["close"].append(round(float(close[i]), 4))
            cols["volume"].append(int(volume[i]))
            cols["currency"].append(meta["currency"])
    table = pa.table(cols, schema=RAW_SCHEMA)
    return _corrupt(table, seed) if corrupt and table.num_rows else table


def _corrupt(t: pa.Table, seed: int) -> pa.Table:
    rng = np.random.default_rng(seed + 1)
    n = t.num_rows
    rows = t.to_pylist()
    picks = rng.choice(n, size=max(4, n // 200), replace=False)
    dup_rows = []
    for j, idx in enumerate(picks):
        r = rows[idx]
        kind = j % 4
        if kind == 0:
            dup_rows.append(dict(r))
        elif kind == 1:
            r["close"] = None
        elif kind == 2:
            r["volume"] = -abs(r["volume"])
        else:
            r["high"], r["low"] = r["low"], r["high"]
    return pa.Table.from_pylist(rows + dup_rows, schema=RAW_SCHEMA)
