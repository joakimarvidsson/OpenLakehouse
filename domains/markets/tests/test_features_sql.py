"""Gold feature SQL validated against hand-computed values on a tiny fixture."""

import datetime as dt
import math

import duckdb
import pyarrow as pa
import pytest
from openlakehouse_markets.pipeline import FEATURES_SQL, pipeline


@pytest.fixture
def con():
    days = [dt.date(2024, 1, 1) + dt.timedelta(days=i) for i in range(30)]
    rows = []
    for sym, base in (("AAA", 100.0), ("BBB", 50.0)):
        for i, d in enumerate(days):
            close = base * (1.01**i) if sym == "AAA" else base * (0.99**i)
            rows.append(
                {
                    "symbol": sym,
                    "trade_date": d,
                    "close": close,
                    "high": close * 1.02,
                    "low": close * 0.98,
                    "volume": 1000,
                }
            )
    c = duckdb.connect()
    c.register("silver", pa.Table.from_pylist(rows))
    return c


def test_features(con):
    out = con.execute(FEATURES_SQL.format(silver="silver")).to_arrow_table().to_pylist()
    assert len(out) == 60
    aaa = [r for r in out if r["symbol"] == "AAA"]
    assert aaa[0]["ret_1d"] is None
    assert math.isclose(aaa[1]["ret_1d"], 0.01, rel_tol=1e-9)
    assert math.isclose(aaa[5]["ret_5d"], 1.01**5 - 1, rel_tol=1e-9)
    assert aaa[18]["vol_20d"] is None and aaa[19]["vol_20d"] is not None
    assert math.isclose(aaa[19]["vol_20d"], 0.0, abs_tol=1e-9)  # constant growth => zero log-ret stdev
    assert math.isclose(aaa[0]["target_ret_fwd_5d"], 1.01**5 - 1, rel_tol=1e-9)
    assert aaa[-1]["target_ret_fwd_5d"] is None
    # cross-sectional rank: AAA always rises, BBB always falls
    assert all(r["ret_1d_xs_rank"] == 1.0 for r in aaa[1:])
    assert math.isclose(aaa[0]["range_pct"], 0.04, rel_tol=1e-9)


def test_params_resolution():
    p = pipeline.resolve_params({"symbols": "3", "inject_errors": "false"})
    assert p["symbols"] == 3 and p["inject_errors"] is False and p["seed"] == 42
    with pytest.raises(ValueError, match="Unknown"):
        pipeline.resolve_params({"bogus": 1})
