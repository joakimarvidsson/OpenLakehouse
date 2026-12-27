"""Evaluation metrics for cross-sectional return forecasts (and generic regression)."""

from __future__ import annotations

import hashlib

import numpy as np
import pandas as pd


def information_coefficients(time: pd.Series, y: np.ndarray, pred: np.ndarray, min_group: int = 3) -> pd.Series:
    """Spearman rank correlation of prediction and target per time period (periods with fewer than
    ``min_group`` rows or constant values are skipped)."""
    df = pd.DataFrame({"t": time.to_numpy(), "y": np.asarray(y, dtype="float64"), "p": np.asarray(pred, "float64")})
    out: dict[object, float] = {}
    for t, g in df.groupby("t", sort=True):
        if len(g) < min_group:
            continue
        ry, rp = g["y"].rank(method="average"), g["p"].rank(method="average")
        if ry.std(ddof=0) == 0 or rp.std(ddof=0) == 0:
            continue
        out[t] = float(np.corrcoef(ry, rp)[0, 1])
    return pd.Series(out, dtype="float64")


def regression_metrics(
    y: np.ndarray, pred: np.ndarray, time: pd.Series | None = None, prefix: str = ""
) -> dict[str, float]:
    y = np.asarray(y, dtype="float64")
    pred = np.asarray(pred, dtype="float64")
    err = pred - y
    out = {
        "rmse": float(np.sqrt(np.mean(err**2))),
        "mae": float(np.mean(np.abs(err))),
        # Fraction of rows where the predicted sign matches the realised sign (zeros count as misses).
        "hit_rate": float(np.mean(np.sign(pred) == np.sign(y))),
    }
    ss_tot = float(np.sum((y - y.mean()) ** 2))
    out["r2"] = float(1 - np.sum(err**2) / ss_tot) if ss_tot > 0 else 0.0
    if time is not None:
        ic = information_coefficients(time, y, pred)
        out["ic_mean"] = float(ic.mean()) if len(ic) else 0.0
        out["ic_std"] = float(ic.std(ddof=1)) if len(ic) > 1 else 0.0
        out["ic_ir"] = float(out["ic_mean"] / out["ic_std"]) if out["ic_std"] > 0 else 0.0
        out["ic_periods"] = float(len(ic))
    return {f"{prefix}{k}": round(v, 12) for k, v in out.items()}


def yes_no_metrics(y: np.ndarray, probability: np.ndarray, prefix: str = "") -> dict[str, float]:
    """How well probabilities order the rows and how far they are from the truth. ``y`` holds both 0 and 1."""
    from sklearn.metrics import average_precision_score, brier_score_loss, log_loss, roc_auc_score

    y = np.asarray(y, dtype="float64")
    p = np.asarray(probability, dtype="float64")
    top = np.argsort(-p, kind="stable")[: max(1, len(p) // 10)]
    out = {
        "auc": roc_auc_score(y, p),
        "avg_precision": average_precision_score(y, p),
        "log_loss": log_loss(y, np.clip(p, 1e-15, 1 - 1e-15)),
        "brier": brier_score_loss(y, np.clip(p, 0, 1)),
        "base_rate": y.mean(),  # share of yes; compare it with mean_prediction and avg_precision
        "mean_prediction": p.mean(),
        "top10_capture": y[top].sum()
        / y.sum(),  # share of all yes among the tenth of the rows with the highest probability
    }
    return {f"{prefix}{k}": round(float(v), 12) for k, v in out.items()}


def category_log_loss(y: np.ndarray, chances: pd.DataFrame) -> float:
    """``y`` holds labels, all of them columns of ``chances``."""
    given = chances.to_numpy("float64")[np.arange(len(y)), chances.columns.get_indexer(y)]
    return float(-np.mean(np.log(np.clip(given, 1e-15, 1))))


def always(shares: dict[str, float], rows: int) -> pd.DataFrame:
    """The answer that says for every row how common each label is: what a model has to beat."""
    return pd.DataFrame(np.tile(list(shares.values()), (rows, 1)), columns=list(shares))


def category_metrics(
    y: np.ndarray, chances: pd.DataFrame, shares: dict[str, float], prefix: str = ""
) -> dict[str, float]:
    """How often the most likely label is the right one, next to always naming the most common one. ``shares`` says how
    common each label was in the rows that the model learned from."""
    order = np.argsort(-chances.to_numpy("float64"), axis=1, kind="stable")
    truth = chances.columns.get_indexer(y)
    first = order[:, 0] == truth
    out = {
        "accuracy": first.mean(),
        "most_common": np.mean(np.asarray(y) == max(shares, key=lambda k: shares[k])),
        "top2_accuracy": (order[:, :2] == truth[:, None]).any(axis=1).mean(),
        # The average over the labels, so that a rare one counts as much as a common one.
        "mean_recall": np.mean([first[truth == k].mean() for k in np.unique(truth)]),
        "log_loss": category_log_loss(y, chances),
        "base_log_loss": category_log_loss(y, always(shares, len(y))),
    }
    return {f"{prefix}{k}": round(float(v), 12) for k, v in out.items()}


def by_label(y: np.ndarray, chances: pd.DataFrame) -> dict[str, dict[str, float]]:
    """For each label: its rows, how many of them were found, and how often it was right when the model named it."""
    said = chances.columns.to_numpy()[chances.to_numpy("float64").argmax(axis=1)]
    y = np.asarray(y, dtype=object)
    out = {}
    for label in chances.columns:
        real, named = y == label, said == label
        hit = float((real & named).sum())
        out[str(label)] = {
            "rows": int(real.sum()),
            "found": round(hit / real.sum(), 4) if real.any() else 0.0,
            "right": round(hit / named.sum(), 4) if named.any() else 0.0,
        }
    return out


def predictions_hash(pred: np.ndarray, decimals: int = 12) -> str:
    """Stable SHA-256 of a prediction vector (rounded, so the hash ignores float noise below 1e-12)."""
    arr = np.round(np.asarray(pred, dtype="float64"), decimals) + 0.0  # + 0.0 folds -0.0 into 0.0
    return hashlib.sha256(np.ascontiguousarray(arr).tobytes()).hexdigest()
