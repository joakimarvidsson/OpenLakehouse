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


def predictions_hash(pred: np.ndarray, decimals: int = 12) -> str:
    """Stable SHA-256 of a prediction vector (rounded, so the hash ignores float noise below 1e-12)."""
    arr = np.round(np.asarray(pred, dtype="float64"), decimals) + 0.0  # + 0.0 folds -0.0 into 0.0
    return hashlib.sha256(np.ascontiguousarray(arr).tobytes()).hexdigest()
