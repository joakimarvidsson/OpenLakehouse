"""Session-based checks shared by market bars and exchange-rate features."""

import datetime as dt
import math

import duckdb
import pyarrow as pa
import pytest
from openlakehouse_markets.pipeline import FEATURES_SQL


def test_rolling_windows_use_observations_not_elapsed_days():
    """Use an independent Python oracle with uneven spacing and nonconstant returns."""
    import statistics

    prices = [100 + i + (i * i % 7) for i in range(28)]
    bars = pa.Table.from_pylist(
        [
            dict(
                symbol="AAA",
                trade_date=dt.date(2024, 1, 1) + dt.timedelta(days=i * 2),
                close=float(price),
            )
            for i, price in reversed(list(enumerate(prices)))
        ]
    )
    with duckdb.connect() as conn:
        conn.register("bars", bars)
        rows = conn.sql(FEATURES_SQL.format(silver="bars")).to_arrow_table().to_pylist()
    assert len(rows) == len(prices)
    returns = [math.log(b / a) for a, b in zip(prices[:-1], prices[1:], strict=True)]
    for i, row in enumerate(rows):
        if i < 19:
            assert row["vol_20d"] is None and row["sma_ratio_5_20"] is None
        else:
            # At observation 20 there are 19 adjacent returns. From 21 onward there are 20.
            window = returns[max(0, i - 20) : i]
            assert row["vol_20d"] == pytest.approx(statistics.stdev(window))
            mean5 = statistics.mean(prices[i - 4 : i + 1])
            mean20 = statistics.mean(prices[i - 19 : i + 1])
            assert row["sma_ratio_5_20"] == pytest.approx(mean5 / mean20 - 1)
        if i < 20:
            assert row["ret_20d"] is None
        else:
            assert row["ret_20d"] == pytest.approx(prices[i] / prices[i - 20] - 1)


def test_cross_section_uses_only_observed_returns_and_preserves_ties():
    prices = {
        "A": [100, 90, 91],
        "B": [100, 100],
        "C": [100, 100],
        "D": [100, 110],
        "NEW": [None, 100],
    }
    bars = pa.Table.from_pylist(
        [
            dict(
                symbol=symbol,
                trade_date=dt.date(2024, 1, day),
                close=float(price),
            )
            for symbol, history in prices.items()
            for day, price in enumerate(history, 1)
            if price is not None
        ]
    )
    with duckdb.connect() as conn:
        conn.register("bars", bars)
        rows = conn.sql(FEATURES_SQL.format(silver="bars")).to_arrow_table().to_pylist()
    ranks = {(row["symbol"], row["trade_date"].day): row["ret_1d_xs_rank"] for row in rows}
    assert all(ranks[symbol, 1] is None for symbol in ("A", "B", "C", "D"))
    assert ranks["NEW", 2] is None
    assert ranks["A", 2] == 0
    assert ranks["B", 2] == ranks["C", 2] == pytest.approx(1 / 3)
    assert ranks["D", 2] == 1
    assert ranks["A", 3] == 0  # A singleton has no strictly lower peers.


def test_future_rate_revision_only_changes_pending_labels_in_the_past():
    """Recompute on uneven calendars and change every observation after a shared cutoff."""
    cutoff = dt.date(2024, 2, 1)
    rows = []
    for symbol, gap in (("EURUSD", 7), ("EURJPY", 5)):
        for i in range(45):
            if i % gap == 0:
                continue
            day = dt.date(2024, 1, 1) + dt.timedelta(days=i)
            rate = (100 + i * i % 13 + i) / 100
            rows.append(dict(symbol=symbol, trade_date=day, close=rate))

    def calculate(values):
        with duckdb.connect(config={"threads": 1}) as db:
            db.register("series", pa.Table.from_pylist(values))
            return db.sql(FEATURES_SQL.format(silver="series")).to_arrow_table().to_pylist()

    history = [r for r in rows if r["trade_date"] <= cutoff]
    revised = [dict(r, close=r["close"] * 2) if r["trade_date"] > cutoff else r for r in rows]
    prefix = calculate(history)
    original = [r for r in calculate(rows) if r["trade_date"] <= cutoff]
    changed = [r for r in calculate(revised[::-1]) if r["trade_date"] <= cutoff]
    label = "target_ret_fwd_5d"
    assert len(prefix) == len(history)
    pending = 0
    for old, full, shock in zip(prefix, original, changed, strict=True):
        prior, actual, updated = (r.pop(label) for r in (old, full, shock))
        assert old == full == shock
        if prior is None:
            pending += 1
            assert updated == pytest.approx(2 * (1 + actual) - 1)
        else:
            assert prior == actual == updated
    assert pending == 10


def test_recorded_ecb_forward_returns_match_five_later_observations():
    """Check every label independently against the recorded rates, including holiday gaps."""
    import csv
    from collections import defaultdict
    from pathlib import Path

    fixture = Path(__file__).resolve().parents[3] / "infra/compose/fixtures/ecb_rates.csv"
    series = defaultdict(list)
    with fixture.open(newline="", encoding="utf-8") as stream:
        for row in csv.DictReader(stream):
            if row["OBS_STATUS"] == "A" and row["CURRENCY_DENOM"] == "EUR":
                series[row["CURRENCY"]].append((dt.date.fromisoformat(row["TIME_PERIOD"]), float(row["OBS_VALUE"])))
    assert len(series) > 1
    bars = []
    expected = {}
    for symbol, rates in series.items():
        rates.sort()
        assert len(rates) > 5
        for i, (day, close) in enumerate(rates):
            bars.append(dict(symbol=symbol, trade_date=day, close=close))
            expected[symbol, day] = rates[i + 5][1] / close - 1 if i + 5 < len(rates) else None

    with duckdb.connect() as con:
        con.register("rates_input", pa.Table.from_pylist(bars[::-1]))
        results = con.sql(FEATURES_SQL.format(silver="rates_input")).to_arrow_table()
    assert len(results) == len(expected) == len(bars)
    for record in results.to_pylist():
        target = expected.pop((record["symbol"], record["trade_date"]))
        actual = record["target_ret_fwd_5d"]
        if target is None:
            assert actual is None
        else:
            assert actual == pytest.approx(target, abs=1e-12)
    assert not expected
