import datetime as dt

import pandas as pd
import pytest
from openlakehouse_ml.features import point_in_time_join, select_feature_columns


def _features():
    return pd.DataFrame(
        {
            "symbol": ["A", "A", "A", "B", "B"],
            "ts": pd.to_datetime(["2024-01-01", "2024-01-03", "2024-01-10", "2024-01-02", "2024-01-05"], utc=True),
            "f": [1.0, 3.0, 10.0, 2.0, 5.0],
        }
    )


def test_never_uses_features_after_the_label_time():
    labels = pd.DataFrame(
        {
            "symbol": ["A", "A", "A", "B", "B"],
            "label_ts": pd.to_datetime(
                ["2024-01-02", "2024-01-05", "2024-01-11", "2024-01-01", "2024-01-04"], utc=True
            ),
            "y": [0, 1, 2, 3, 4],
        }
    )
    out = point_in_time_join(labels, _features(), entity="symbol", label_time="label_ts", feature_time="ts")
    assert out["f"].tolist()[:3] == [1.0, 3.0, 10.0]
    assert pd.isna(out["f"].iloc[3])  # B has no feature row on or before 2024-01-01
    assert out["f"].iloc[4] == 2.0  # B's 2024-01-05 row is in the future of 2024-01-04
    # The core property: every used feature row is at or before its label.
    used = out.dropna(subset=["feature_ts"])
    assert (used["feature_ts"] <= used["label_ts"]).all()


def test_property_holds_on_random_data_in_any_order():
    import numpy as np

    rng = np.random.default_rng(0)
    n = 400
    feats = pd.DataFrame(
        {
            "e": rng.integers(0, 5, n),
            "t": pd.Timestamp("2024-01-01", tz="UTC") + pd.to_timedelta(rng.integers(0, 1000, n), unit="h"),
            "v": rng.normal(size=n),
        }
    )
    labels = pd.DataFrame(
        {
            "e": rng.integers(0, 5, 200),
            "lt": pd.Timestamp("2024-01-01", tz="UTC") + pd.to_timedelta(rng.integers(0, 1000, 200), unit="h"),
        }
    )
    out = point_in_time_join(labels, feats, entity="e", label_time="lt", feature_time="t", inclusive=False)
    assert len(out) == len(labels) and out["lt"].tolist() == labels["lt"].tolist()  # original order kept
    for _, row in out.dropna(subset=["feature_t"]).iterrows():
        cand = feats[(feats["e"] == row["e"]) & (feats["t"] < row["lt"])]
        assert row["feature_t"] == cand["t"].max()  # the latest strictly-earlier row of the same entity
        assert row["feature_t"] < row["lt"]


def test_exact_match_inclusive_and_exclusive():
    labels = pd.DataFrame({"symbol": ["A"], "label_ts": pd.to_datetime(["2024-01-03"], utc=True)})
    inc = point_in_time_join(labels, _features(), entity="symbol", label_time="label_ts", feature_time="ts")
    exc = point_in_time_join(
        labels, _features(), entity="symbol", label_time="label_ts", feature_time="ts", inclusive=False
    )
    assert inc["f"].iloc[0] == 3.0 and exc["f"].iloc[0] == 1.0


def test_availability_lag_and_tolerance():
    labels = pd.DataFrame({"symbol": ["A", "A"], "label_ts": pd.to_datetime(["2024-01-03", "2024-01-09"], utc=True)})
    lagged = point_in_time_join(
        labels,
        _features(),
        entity="symbol",
        label_time="label_ts",
        feature_time="ts",
        availability_lag=dt.timedelta(days=1),
    )
    # The 2024-01-03 row only becomes available on 2024-01-04.
    assert lagged["f"].tolist() == [1.0, 3.0]
    tol = point_in_time_join(
        labels, _features(), entity="symbol", label_time="label_ts", feature_time="ts", tolerance=dt.timedelta(days=2)
    )
    assert tol["f"].iloc[0] == 3.0 and pd.isna(tol["f"].iloc[1])  # last row 6 days old: too stale


def test_join_validates_inputs():
    labels = pd.DataFrame({"symbol": ["A"], "label_ts": ["2024-01-03"], "f": [1]})
    with pytest.raises(ValueError, match="also present"):
        point_in_time_join(labels, _features(), entity="symbol", label_time="label_ts", feature_time="ts")
    with pytest.raises(ValueError, match="availability_lag"):
        point_in_time_join(
            labels.drop(columns="f"),
            _features(),
            entity="symbol",
            label_time="label_ts",
            feature_time="ts",
            availability_lag=dt.timedelta(days=-1),
        )
    with pytest.raises(ValueError, match="no column"):
        point_in_time_join(labels, _features(), entity="sym", label_time="label_ts", feature_time="ts")


TYPES = {
    "symbol": "string",
    "trade_date": "date32[day]",
    "close": "double",
    "ret_1d": "double",
    "volume": "int64",
    "target_ret_fwd_5d": "double",
    "label_other": "double",
}


def test_select_all_numeric_features_excludes_labels_and_ids():
    cols = select_feature_columns(TYPES, target="target_ret_fwd_5d", exclude=["symbol", "trade_date"])
    assert cols == ["close", "ret_1d", "volume"]


def test_select_requested_features_validated():
    assert select_feature_columns(TYPES, target="target_ret_fwd_5d", exclude=[], requested=["ret_1d"]) == ["ret_1d"]
    for bad, msg in (
        (["target_ret_fwd_5d"], "cannot be features"),
        (["label_other"], "cannot be features"),
        (["nope"], "unknown"),
    ):
        with pytest.raises(ValueError, match=msg):
            select_feature_columns(TYPES, target="target_ret_fwd_5d", exclude=["trade_date"], requested=bad)
    # Text may be a feature when it is named (ADR-0173); a date may not.
    assert select_feature_columns(TYPES, target="target_ret_fwd_5d", exclude=[], requested=["symbol"]) == ["symbol"]
    with pytest.raises(ValueError, match="numeric or text"):
        select_feature_columns(TYPES, target="target_ret_fwd_5d", exclude=[], requested=["trade_date"])
