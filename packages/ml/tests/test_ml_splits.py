import pandas as pd
import pytest
from ml_testutil import synthetic_features
from openlakehouse_ml.splits import time_split


def test_time_split_has_embargo_gap_and_no_overlap():
    df = synthetic_features(n_symbols=3, n_days=50)
    s = time_split(df, "trade_date", test_fraction=0.2, embargo=5)
    train_days, test_days = set(s.train.trade_date), set(s.test.trade_date)
    assert not train_days & test_days
    assert max(train_days) < min(test_days)
    all_days = sorted(df.trade_date.unique())
    gap = [d for d in all_days if max(train_days) < d < min(test_days)]
    assert len(gap) == 5 == len(s.dropped_periods)
    assert len(test_days) == 10 and len(train_days) == 35
    # Every row of a period stays together.
    assert len(s.train) == 35 * 3 and len(s.test) == 10 * 3


def test_embargo_covers_label_horizon():
    """With a 5-period forward label, the last training label ends before the first test period."""
    df = synthetic_features(n_symbols=2, n_days=40)
    s = time_split(df, "trade_date", 0.25, embargo=5)
    days = sorted(df.trade_date.unique())
    last_train = days.index(s.train_end)
    first_test = days.index(s.test_start)
    assert last_train + 5 < first_test


def test_time_split_is_independent_of_row_order():
    df = synthetic_features(n_symbols=3, n_days=30)
    a = time_split(df, "trade_date", 0.3, 2)
    b = time_split(df.sample(frac=1, random_state=1), "trade_date", 0.3, 2)
    assert set(a.test.trade_date) == set(b.test.trade_date)
    assert len(a.train) == len(b.train)


@pytest.mark.parametrize(
    ("kw", "msg"),
    [
        ({"test_fraction": 0}, "test_fraction"),
        ({"test_fraction": 1.0}, "test_fraction"),
        ({"embargo": -1}, "embargo"),
        ({"embargo": 100}, "not enough time periods"),
    ],
)
def test_time_split_rejects_bad_arguments(kw, msg):
    df = synthetic_features(n_symbols=1, n_days=20)
    args = {"test_fraction": 0.2, "embargo": 0, **kw}
    with pytest.raises(ValueError, match=msg):
        time_split(df, "trade_date", **args)


def test_time_split_rejects_null_times_and_unknown_column():
    df = pd.DataFrame({"t": [1, None, 3], "x": [1, 2, 3]})
    with pytest.raises(ValueError, match="nulls"):
        time_split(df, "t")
    with pytest.raises(ValueError, match="not in data"):
        time_split(df, "nope")
