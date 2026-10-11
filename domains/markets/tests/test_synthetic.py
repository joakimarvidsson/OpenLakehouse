import datetime as dt

import pyarrow.compute as pc
from openlakehouse_markets import synthetic


def test_deterministic():
    a = synthetic.generate(5, dt.date(2024, 1, 1), dt.date(2024, 2, 1), seed=7)
    b = synthetic.generate(5, dt.date(2024, 1, 1), dt.date(2024, 2, 1), seed=7)
    assert a.equals(b)
    c = synthetic.generate(5, dt.date(2024, 1, 1), dt.date(2024, 2, 1), seed=8)
    assert not a.equals(c)


def test_windows_are_consistent_with_full_history():
    full = synthetic.generate(3, dt.date(2024, 1, 1), dt.date(2024, 3, 1), corrupt=False)
    part = synthetic.generate(3, dt.date(2024, 2, 1), dt.date(2024, 3, 1), corrupt=False)
    full_part = full.filter(pc.greater_equal(full["date"], "2024-02-01"))
    assert full_part.sort_by([("symbol", "ascending"), ("date", "ascending")]).equals(
        part.sort_by([("symbol", "ascending"), ("date", "ascending")])
    )


def test_weekdays_only_and_clean_rows_valid():
    t = synthetic.generate(4, dt.date(2024, 1, 1), dt.date(2024, 1, 31), corrupt=False)
    for row in t.to_pylist():
        assert dt.date.fromisoformat(row["date"]).weekday() < 5
        assert row["low"] <= min(row["open"], row["close"]) <= max(row["open"], row["close"]) <= row["high"]
        assert row["volume"] > 0


def test_corruption_injected():
    clean = synthetic.generate(10, dt.date(2024, 1, 1), dt.date(2024, 6, 30), corrupt=False)
    dirty = synthetic.generate(10, dt.date(2024, 1, 1), dt.date(2024, 6, 30))
    assert dirty.num_rows > clean.num_rows  # duplicates appended
    assert dirty["close"].null_count > 0
    assert pc.sum(pc.less(dirty["volume"], 0)).as_py() > 0
