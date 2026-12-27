"""Training of yes/no models, of models with text columns (ADR-0173) and of TabICL (ADR-0177).

See ``tabular_pyfunc`` for the model itself."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from .models import fit, pip_requirements
from .tabular_pyfunc import FILES, TabularModel, save_native

SMOOTHING = 100  # a value counts as if 100 average rows came with it, so rare values stay near the average
FOLDS = 5
IMPORTANCE_ROWS = 20_000
STRONG_AUC, MAIN_SHARE = 0.9, 0.4


def _rates(values: pd.Series, y: np.ndarray, base: float) -> tuple[dict[str, float], float]:
    """The smoothed average of ``y`` for each value, and for rows without a value."""
    total = pd.Series(y).groupby(values.to_numpy(), dropna=False).agg(["sum", "count"])
    rate = (total["sum"] + SMOOTHING * base) / (total["count"] + SMOOTHING)
    known = rate[rate.index.notna()]
    missing = rate[rate.index.isna()]
    return {str(k): float(v) for k, v in known.items()}, float(missing.iloc[0]) if len(missing) else base


def fit_tabular(
    family: str, X: pd.DataFrame, y: np.ndarray, text: set[str], hyperparams: dict[str, Any], seed: int, task: str
) -> tuple[TabularModel, dict[str, Any]]:
    """Train on ``X`` (numbers as float64, the ``text`` columns as strings). The rates that a training row is given come
    from the other four fifths of the rows: with its own answer in it, a rare value would tell the answer."""
    y = np.asarray(y, dtype="float64")
    base = float(y.mean())
    fold = np.random.default_rng(seed).integers(0, FOLDS, len(X))
    columns, encoded = [], {}
    for name in X.columns:
        if name not in text:
            columns.append({"name": name, "levels": None, "missing": None})
            encoded[name] = X[name].astype("float64")
            continue
        levels, missing = _rates(X[name], y, base)
        columns.append({"name": name, "levels": levels, "missing": missing})
        own = np.full(len(X), base)
        for k in range(FOLDS):
            held, rest = fold == k, fold != k
            if held.any() and rest.any():
                lv, miss = _rates(X[name][rest], y[rest], float(y[rest].mean()))
                part = X[name][held]
                rate = part.map(lv).astype("float64").fillna(base).mask(part.isna(), miss)
                own[held] = rate.to_numpy()
        encoded[name] = pd.Series(own, index=X.index)
    config: dict[str, Any] = {"family": family, "task": task, "base": base, "columns": columns}
    if family == "tabicl":
        from .foundation import fit_context

        native, config["tabicl"], info = fit_context(pd.DataFrame(encoded, index=X.index), y, hyperparams, seed, task)
        return TabularModel.of(config, native), info
    fitted = fit(family, pd.DataFrame(encoded, index=X.index), y, hyperparams, seed, task)
    native = fitted.model
    if family == "pytorch-mlp":
        config["mlp"] = native.config
        native = {k: v.numpy() for k, v in native.net.state_dict().items()}
    return TabularModel.of(config, native), fitted.info


def column_shares(
    model: TabularModel, X: pd.DataFrame, y: np.ndarray, seed: int, most: int = IMPORTANCE_ROWS
) -> dict[str, float]:
    """What each column adds to the result: how much worse the model orders the rows (yes/no), or how much larger the
    error gets, when that column is shuffled. As shares of 1, largest first."""
    rng = np.random.default_rng(seed)
    if len(X) > most:
        rows = np.sort(rng.choice(len(X), most, replace=False))
        X, y = X.iloc[rows], y[rows]
    if model.config["task"] == "classification":
        if len(np.unique(y)) < 2:
            return {}
        from sklearn.metrics import roc_auc_score as quality
    else:

        def quality(truth: np.ndarray, pred: np.ndarray) -> float:
            return -float(np.sqrt(np.mean((truth - pred) ** 2)))

    Z = model.encode(X)
    best = quality(y, model.predict_encoded(Z))
    lost = {}
    for name in Z.columns:
        shuffled = Z.assign(**{name: rng.permutation(Z[name].to_numpy())})
        lost[name] = max(0.0, float(best - quality(y, model.predict_encoded(shuffled))))
    total = sum(lost.values())
    if total <= 0:
        return {}
    return {k: round(v / total, 4) for k, v in sorted(lost.items(), key=lambda kv: -kv[1])}


def gives_answer_away(auc: float, shares: dict[str, float]) -> str | None:
    """The column that a very good yes/no model rests on, if there is one. Such a column is often filled in after the
    answer is known."""
    if auc <= STRONG_AUC or not shares:
        return None
    name, share = next(iter(shares.items()))
    return name if share >= MAIN_SHARE else None


def log_tabular(model: TabularModel, input_example: pd.DataFrame, signature: Any) -> Any:
    import mlflow

    from . import tabular_pyfunc

    family = model.config["family"]
    reqs = pip_requirements(family)
    if family == "pytorch-mlp":  # the network is applied with numpy
        reqs = [r for r in reqs if not r.startswith("torch==")]
    with tempfile.TemporaryDirectory() as d:
        native, config = Path(d) / FILES[family], Path(d) / "config.json"
        save_native(family, model.native, str(native))
        config.write_text(json.dumps(model.config), encoding="utf-8")
        artifacts = {"model": str(native), "config": str(config)}
        if family == "tabicl":  # the weights go with the model, so it works without a download
            artifacts["weights"] = model.native["weights"]
        return mlflow.pyfunc.log_model(
            name="model",
            python_model=tabular_pyfunc.__file__,
            artifacts=artifacts,
            signature=signature,
            input_example=input_example,
            pip_requirements=reqs,
        )
