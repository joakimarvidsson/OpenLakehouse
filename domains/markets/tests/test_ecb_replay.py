"""Verify the checkout-local ECB example and its numerical comparison boundary."""

import runpy
from pathlib import Path

import pyarrow as pa

demo = runpy.run_path(str(Path(__file__).resolve().parents[3] / "scripts/ecb_replay.py"))


def test_recorded_replay():
    result = demo["replay"]()
    assert result["source_rates_verified"] == 1890
    assert result["currency_pairs"] == 15
    assert result["delivered_rows"] == 3780
    assert result["unique_observations"] == 1890
    assert result["gold_replay_equal"]
    assert result["historical_rows_verified"] == 945
    assert result["labels_matured"] == 75
    assert result["forward_returns_verified"] == 1815


def test_tolerance_is_limited_to_rolling_aggregates():
    def bars(vol, close=1.0):
        return pa.table({"vol_20d": [vol, 0.0], "close": [close, 1.0]})

    same = demo["same_history"]
    assert same(bars(0.0), bars(1e-15))
    assert not same(bars(0.0), bars(1e-6))
    assert not same(bars(0.0), bars(None))
    assert not same(bars(0.0), bars(0.0, 1.0 + 1e-15))


def test_repeated_label_error_preserving_null_counts_fails(monkeypatch):
    import pytest

    replay = demo["replay"]
    sql = demo["FEATURES_SQL"]
    wrong = sql.replace("lead(close, 5) OVER w / close - 1", "lead(close, 5) OVER w / close - 0.9")
    assert wrong != sql
    monkeypatch.setitem(replay.__globals__, "FEATURES_SQL", wrong)
    with pytest.raises(ValueError, match="forward return"):
        replay()


def test_uniform_rate_scaling_fails_even_when_returns_match(monkeypatch):
    import pytest

    replay = demo["replay"]
    sql = demo["GOOD_SQL"]
    wrong = sql.replace("CAST(value AS DOUBLE) AS close", "2 * CAST(value AS DOUBLE) AS close")
    assert wrong != sql
    monkeypatch.setitem(replay.__globals__, "GOOD_SQL", wrong)
    with pytest.raises(ValueError, match="source rates"):
        replay()


def test_replay_rejects_wrong_gold_quote_after_correct_feature_calculation(monkeypatch):
    import pytest

    replay = demo["replay"]
    sql = demo["FEATURES_SQL"]
    wrong = f"SELECT * REPLACE (close * 2 AS close) FROM ({sql}) ORDER BY symbol, trade_date"
    monkeypatch.setitem(replay.__globals__, "FEATURES_SQL", wrong)
    with pytest.raises(ValueError, match="Gold quote"):
        replay()


def test_repeatable_infinite_feature_fails(monkeypatch):
    import pytest

    replay = demo["replay"]
    sql = demo["FEATURES_SQL"]
    wrong = f"SELECT * REPLACE ('Infinity'::DOUBLE AS vol_20d) FROM ({sql}) ORDER BY symbol, trade_date"
    monkeypatch.setitem(replay.__globals__, "FEATURES_SQL", wrong)
    with pytest.raises(ValueError, match="Non-finite Gold feature: vol_20d"):
        replay()
