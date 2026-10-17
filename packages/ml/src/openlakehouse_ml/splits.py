"""Time-based train/test splits with an embargo gap (no look-ahead leakage).

Rows are split by *time period* (unique values of the time column), never by row: every row of a period
lands on the same side. The last ``test_fraction`` of the periods is the test set; the ``embargo`` periods
immediately before it are dropped from both sides. With a label that looks ``h`` periods ahead (for example
``target_ret_fwd_5d``: h = 5), an embargo of at least ``h`` guarantees that no training label overlaps the
test window.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class TimeSplit:
    train: pd.DataFrame
    test: pd.DataFrame
    train_start: object
    train_end: object
    test_start: object
    test_end: object
    embargo_periods: int
    dropped_periods: list

    def summary(self) -> dict[str, object]:
        return {
            "n_train": len(self.train),
            "n_test": len(self.test),
            "train_start": str(self.train_start),
            "train_end": str(self.train_end),
            "test_start": str(self.test_start),
            "test_end": str(self.test_end),
            "embargo_periods": self.embargo_periods,
        }


def time_split(df: pd.DataFrame, time_col: str, test_fraction: float = 0.2, embargo: int = 0) -> TimeSplit:
    """Split ``df`` into train and test by time with ``embargo`` periods removed between them."""
    if time_col not in df.columns:
        raise ValueError(f"time column {time_col!r} not in data")
    if not 0 < test_fraction < 1:
        raise ValueError("test_fraction must be between 0 and 1 (exclusive)")
    if embargo < 0:
        raise ValueError("embargo must be >= 0")
    if df[time_col].isna().any():
        raise ValueError(f"time column {time_col!r} has nulls")
    periods = np.sort(df[time_col].unique())
    n = len(periods)
    n_test = max(1, int(round(n * test_fraction)))
    n_train = n - n_test - embargo
    if n_train < 1:
        raise ValueError(
            f"not enough time periods ({n}) for test_fraction={test_fraction} and embargo={embargo}: "
            "no training data would remain"
        )
    train_periods = periods[:n_train]
    dropped = periods[n_train : n_train + embargo]
    test_periods = periods[n_train + embargo :]
    train = df[df[time_col].isin(train_periods)]
    test = df[df[time_col].isin(test_periods)]
    return TimeSplit(
        train=train,
        test=test,
        train_start=train_periods[0],
        train_end=train_periods[-1],
        test_start=test_periods[0],
        test_end=test_periods[-1],
        embargo_periods=embargo,
        dropped_periods=list(dropped),
    )
