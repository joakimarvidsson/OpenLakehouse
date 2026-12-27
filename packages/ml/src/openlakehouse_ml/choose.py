"""Which model family fits a table best (ADR-0178): each learns from the earlier part of the training rows and is
measured on the later part. The test rows have no say, so the result on them stays honest."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from .metrics import always, category_log_loss
from .models import FAMILIES, parse_hyperparams
from .splits import time_split
from .tabular import fit_tabular

BEST = "best"
LEARN_ROWS, MEASURE_ROWS = 50_000, 10_000
# With more rows than this, a family that learns from all of them is better than one that reads a few thousand.
FEW_ROWS = 20_000
LATER = 0.25  # of the training periods
AVERAGE = "average"  # always the same answer: what a model has to beat


@dataclass
class Choice:
    family: str
    measure: str  # log_loss or rmse; lower is better
    scores: dict[str, float]  # best first, with ``average``
    left_out: dict[str, str] = field(default_factory=dict)

    @property
    def useful(self) -> bool:
        return self.scores[self.family] < self.scores[AVERAGE]

    def as_json(self) -> str:
        return json.dumps({"measure": self.measure, "scores": self.scores})


def _some(df: pd.DataFrame, most: int, rng: np.random.Generator) -> pd.DataFrame:
    return df if len(df) <= most else df.iloc[np.sort(rng.choice(len(df), most, replace=False))]


def choose(
    train: pd.DataFrame,
    inputs: Callable[[pd.DataFrame], pd.DataFrame],
    target: str,
    time_col: str,
    text: set[str],
    task: str,
    seed: int,
    embargo: int,
    log: Callable[[str], None],
) -> Choice:
    """``inputs`` gives the features of some rows. Families that cannot run here are left out, with the reason."""
    yes_no, several = task == "classification", task == "categories"
    periods = train[time_col].nunique()
    room = periods - max(1, round(periods * LATER)) - 1
    if room < 0:
        raise ValueError("model_family=best needs at least two periods before the test rows. Name a family instead")
    if room < embargo:
        log(f"Only {periods} periods to compare on, so {room} instead of {embargo} are left out in between")
    split = time_split(train, time_col, LATER, min(embargo, room))
    rng = np.random.default_rng(seed)
    early, late = _some(split.train, LEARN_ROWS, rng), _some(split.test, MEASURE_ROWS, rng)
    if several:  # a label that only came later cannot be learned from the earlier rows
        late = late[late[target].isin(early[target].unique())]
        if early[target].nunique() < 2 or late.empty:
            raise ValueError("model_family=best needs two labels in the earlier training rows. Name a family")
    y, truth = (rows[target].to_numpy(object if several else "float64") for rows in (early, late))
    if yes_no and (len(np.unique(y)) < 2 or len(np.unique(truth)) < 2):
        raise ValueError("model_family=best needs both answers in the earlier and later training rows. Name a family")
    X, X_late = inputs(early), inputs(late)

    def error(pred: Any) -> float:
        if several:
            return round(category_log_loss(truth, pred), 6)
        if yes_no:
            p = np.clip(pred, 1e-6, 1 - 1e-6)
            return round(float(-np.mean(truth * np.log(p) + (1 - truth) * np.log(1 - p))), 6)
        return round(float(np.sqrt(np.mean((pred - truth) ** 2))), 6)

    average: Any = np.full(len(truth), 0.0 if several else y.mean())
    if several:
        average = always(early[target].value_counts(normalize=True).to_dict(), len(truth))
    scores, left_out = {AVERAGE: error(average)}, {}
    for family in FAMILIES:
        if family == "tabicl" and len(train) > FEW_ROWS:
            left_out[family] = f"more than {FEW_ROWS} rows"
            continue
        began = time.monotonic()
        try:
            model, _ = fit_tabular(family, X, y, text, parse_hyperparams(family, None), seed, task)
            score = error(model.predict(None, X_late))
            if not np.isfinite(score):
                raise ValueError("its answers are not numbers")
        except Exception as e:  # noqa: BLE001 — one family that cannot run leaves the others
            left_out[family] = str(e)[:300] or type(e).__name__
            log(f"{family} is left out: {left_out[family]}")
            continue
        scores[family], took = score, time.monotonic() - began
        log(f"{family}: {score} on {len(late)} later rows after {len(early)} earlier ones, {took:.0f} s")
    tried = [f for f in scores if f != AVERAGE]
    if not tried:
        raise ValueError(f"no model family could be trained: {left_out}")
    winner = min(tried, key=lambda f: scores[f])
    ordered = dict(sorted(scores.items(), key=lambda kv: kv[1]))
    return Choice(winner, "log_loss" if yes_no or several else "rmse", ordered, left_out)
