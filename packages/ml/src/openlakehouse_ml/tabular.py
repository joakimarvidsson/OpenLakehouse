"""Training of yes/no models, of models with text columns (ADR-0173), of TabICL (ADR-0177) and of models that choose
one of several labels (ADR-0183).

See ``tabular_pyfunc`` for the model itself."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from .metrics import category_log_loss
from .models import fit, pip_requirements
from .tabular_pyfunc import FILES, TabularModel, save_native

SMOOTHING = 100  # a value counts as if 100 average rows came with it, so rare values stay near the average
FOLDS = 5
IMPORTANCE_ROWS = 20_000
STRONG_AUC, MAIN_SHARE = 0.9, 0.4
STRONG_LEAD = 0.8  # of a model that chooses a label: the share of the error of always giving the average it avoids
MOST_LABELS = 20
LEAST_ROWS = 20  # of a label, to learn it
OTHER = "(other)"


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
    from the other four fifths of the rows: with its own answer in it, a rare value would tell the answer.
    For ``categories``, ``y`` holds labels."""
    if task == "categories":
        return _one_for_each_label(family, X, y, text, hyperparams, seed)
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


def labels_of(y: pd.Series) -> list[str]:
    """The labels to learn, most common first. The rare ones, and those after the twentieth, become ``(other)``."""
    counts = y.value_counts()
    counts = counts[counts >= LEAST_ROWS].sort_index().sort_values(ascending=False, kind="stable")
    keep = [str(k) for k in counts.index[:MOST_LABELS]]
    if int(counts.iloc[:MOST_LABELS].sum()) < len(y) and OTHER not in keep:
        keep = keep[: MOST_LABELS - 1]
        if int(y.isin(keep).sum()) <= len(y) - LEAST_ROWS:
            keep.append(OTHER)
    return keep


def as_label(y: pd.Series, labels: list[str]) -> pd.Series:
    """One of ``labels`` for each row, empty where none fits."""
    return y.where(y.isin(labels), OTHER if OTHER in labels else None)


def _one_for_each_label(
    family: str, X: pd.DataFrame, y: np.ndarray, text: set[str], hyperparams: dict[str, Any], seed: int
) -> tuple[TabularModel, dict[str, Any]]:
    """One yes/no model for each label, so that every family can do it, and text is encoded by its own rate for each
    label."""
    y = np.asarray(y, dtype=object)
    counts = pd.Series(y).value_counts().sort_index().sort_values(ascending=False, kind="stable")
    parts, info = [], {}
    for label in counts.index:
        part, info = fit_tabular(family, X, (y == label).astype("float64"), text, hyperparams, seed, "classification")
        parts.append(part)
    config = {
        "family": family,
        "task": "categories",
        "labels": [str(x) for x in counts.index],
        "shares": [float(n / len(y)) for n in counts],
        "parts": [m.config for m in parts],
    }
    return TabularModel.of(config, [m.native for m in parts]), {**info, "labels": len(parts)}


def column_shares(
    model: TabularModel, X: pd.DataFrame, y: np.ndarray, seed: int, most: int = IMPORTANCE_ROWS
) -> dict[str, float]:
    """What each column adds to the result: how much worse the model orders the rows (yes/no), or how much larger the
    error gets, when that column is shuffled. As shares of 1, largest first."""
    several = model.config["task"] == "categories"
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
            return -category_log_loss(truth, pred) if several else -float(np.sqrt(np.mean((truth - pred) ** 2)))

    # Text has another number for each label, so there the columns are shuffled before they become numbers.
    Z = X if several else model.encode(X)

    def answer(rows: pd.DataFrame) -> Any:
        return model.predict(None, rows) if several else model.predict_encoded(rows)

    best = quality(y, answer(Z))
    lost = {}
    for name in Z.columns:
        shuffled = Z.assign(**{name: rng.permutation(Z[name].to_numpy())})
        lost[name] = max(0.0, float(best - quality(y, answer(shuffled))))
    total = sum(lost.values())
    if total <= 0:
        return {}
    return {k: round(v / total, 4) for k, v in sorted(lost.items(), key=lambda kv: -kv[1])}


def gives_answer_away(result: float, shares: dict[str, float], strong: float = STRONG_AUC) -> str | None:
    """The column that a very good model of a yes/no question or of a label rests on, if there is one. Such a column is
    often filled in after the answer is known. ``result`` is the AUC, or the lead with ``STRONG_LEAD``."""
    if result <= strong or not shares:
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
        config = Path(d) / "config.json"
        config.write_text(json.dumps(model.config), encoding="utf-8")
        artifacts = {"config": str(config)}
        several = model.config["task"] == "categories"
        natives = {f"model_{i}": n for i, n in enumerate(model.native)} if several else {"model": model.native}
        for key, native in natives.items():
            path = Path(d) / (f"{key}_{FILES[family]}" if several else FILES[family])
            save_native(family, native, str(path))
            artifacts[key] = str(path)
            if family == "tabicl":  # the weights go with the model, so it works without a download
                artifacts["weights"] = native["weights"]
        return mlflow.pyfunc.log_model(
            name="model",
            python_model=tabular_pyfunc.__file__,
            artifacts=artifacts,
            signature=signature,
            input_example=input_example,
            pip_requirements=reqs,
        )
