"""Model families for tabular training: hyperparameter validation, deterministic fitting, MLflow logging.

Every family trains with a fixed seed and a single thread by default, so the same data and parameters give
bit-identical models (ADR-0022). Gradient-boosting models are logged in their native formats (LightGBM text,
XGBoost UBJSON, CatBoost cbm) and scikit-learn models with skops, so loading a registered model never
unpickles arbitrary objects.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from importlib.metadata import version
from typing import Any

import numpy as np
import pandas as pd

FAMILIES = ("sklearn-linear", "random-forest", "lightgbm", "xgboost", "catboost", "pytorch-mlp", "tabicl")

_NUM = (int, float)
_INT = (int,)
_BOOL = (bool,)

# Allowed hyperparameters per family (anything else is rejected at submit time) and their defaults.
HYPERPARAMS: dict[str, dict[str, tuple[type, ...]]] = {
    "sklearn-linear": {"alpha": _NUM, "fit_intercept": _BOOL},
    "random-forest": {
        "n_estimators": _INT,
        "max_depth": _INT,
        "min_samples_leaf": _INT,
        "max_features": (float, int, str),
        "n_jobs": _INT,
    },
    "lightgbm": {
        "num_boost_round": _INT,
        "learning_rate": _NUM,
        "num_leaves": _INT,
        "max_depth": _INT,
        "min_data_in_leaf": _INT,
        "feature_fraction": _NUM,
        "bagging_fraction": _NUM,
        "bagging_freq": _INT,
        "lambda_l1": _NUM,
        "lambda_l2": _NUM,
        "num_threads": _INT,
    },
    "xgboost": {
        "num_boost_round": _INT,
        "learning_rate": _NUM,
        "max_depth": _INT,
        "min_child_weight": _NUM,
        "subsample": _NUM,
        "colsample_bytree": _NUM,
        "reg_lambda": _NUM,
        "reg_alpha": _NUM,
        "nthread": _INT,
    },
    "catboost": {
        "iterations": _INT,
        "learning_rate": _NUM,
        "depth": _INT,
        "l2_leaf_reg": _NUM,
        "thread_count": _INT,
    },
    "pytorch-mlp": {
        "hidden_layers": _INT,
        "hidden_units": _INT,
        "epochs": _INT,
        "batch_size": _INT,
        "learning_rate": _NUM,
        "weight_decay": _NUM,
        "device": (str,),
        "num_threads": _INT,
    },
    "tabicl": {"context_rows": _INT, "n_estimators": _INT, "device": (str,), "num_threads": _INT},
}

DEFAULTS: dict[str, dict[str, Any]] = {
    "sklearn-linear": {"alpha": 1.0, "fit_intercept": True},
    "random-forest": {"n_estimators": 200, "max_depth": 6, "min_samples_leaf": 20, "max_features": 1.0, "n_jobs": 1},
    "lightgbm": {
        "num_boost_round": 200,
        "learning_rate": 0.05,
        "num_leaves": 15,
        "min_data_in_leaf": 20,
        "feature_fraction": 0.9,
        "bagging_fraction": 0.8,
        "bagging_freq": 1,
        "num_threads": 1,
    },
    "xgboost": {
        "num_boost_round": 200,
        "learning_rate": 0.05,
        "max_depth": 4,
        "min_child_weight": 5.0,
        "subsample": 0.8,
        "colsample_bytree": 0.9,
        "nthread": 1,
    },
    "catboost": {"iterations": 300, "learning_rate": 0.05, "depth": 4, "thread_count": 1},
    "pytorch-mlp": {
        "hidden_layers": 2,
        "hidden_units": 32,
        "epochs": 60,
        "batch_size": 256,
        "learning_rate": 0.001,
        "weight_decay": 0.0,
        "device": "auto",
        "num_threads": 1,
    },
    # Nothing is trained: the rows it reads before it answers, and how many times it does so in another order.
    "tabicl": {"context_rows": 4000, "n_estimators": 1, "device": "auto", "num_threads": 4},
}


def parse_hyperparams(family: str, raw: str | dict[str, Any] | None) -> dict[str, Any]:
    """Validate a JSON object of hyperparameters for ``family`` and merge it over the defaults."""
    if family not in FAMILIES:
        raise ValueError(f"model_family must be one of {', '.join(FAMILIES)}")
    if raw is None or raw == "":
        given: Any = {}
    elif isinstance(raw, str):
        try:
            given = json.loads(raw)
        except json.JSONDecodeError as e:
            raise ValueError(f"hyperparams is not valid JSON: {e.msg}") from None
    else:
        given = raw
    if not isinstance(given, dict):
        raise ValueError("hyperparams must be a JSON object")
    spec = HYPERPARAMS[family]
    unknown = sorted(set(given) - set(spec))
    if unknown:
        raise ValueError(f"unknown hyperparameters for {family}: {unknown}; allowed: {sorted(spec)}")
    for k, v in given.items():
        ok = isinstance(v, spec[k]) and not (isinstance(v, bool) and bool not in spec[k])
        if not ok:
            raise ValueError(f"hyperparameter {k} has invalid type {type(v).__name__}")
        if isinstance(v, (int, float)) and not isinstance(v, bool) and (not np.isfinite(v) or v < 0):
            raise ValueError(f"hyperparameter {k} must be a finite, non-negative number")
    merged = {**DEFAULTS[family], **given}
    if "device" in spec:
        from .torch_mlp import DEVICES

        if merged["device"] not in DEVICES:
            raise ValueError(f"hyperparameter device must be one of {', '.join(DEVICES)}")
    if family == "tabicl":
        for k, low, high in (("context_rows", 50, 50_000), ("n_estimators", 1, 32), ("num_threads", 1, 64)):
            if not low <= merged[k] <= high:
                raise ValueError(f"hyperparameter {k} must be between {low} and {high:,}")
    if family == "pytorch-mlp":
        for k in ("hidden_layers", "hidden_units", "epochs", "batch_size", "num_threads"):
            if merged[k] < 1:
                raise ValueError(f"hyperparameter {k} must be at least 1")
        if merged["hidden_layers"] > 8 or merged["hidden_units"] > 4096:
            raise ValueError("at most 8 hidden layers of at most 4096 units")
    return merged


@dataclass
class FittedModel:
    family: str
    model: Any
    features: list[str]
    hyperparams: dict[str, Any]
    # Facts about how it was trained that are not hyperparameters (pytorch-mlp: the device used).
    info: dict[str, Any] = field(default_factory=dict)

    def predict(self, X: pd.DataFrame) -> np.ndarray:
        X = X[self.features].astype("float64")
        if self.family == "lightgbm":
            return np.asarray(self.model.predict(X), dtype="float64")
        if self.family == "pytorch-mlp":
            return self.model.predict_frame(X)
        if self.family == "xgboost":
            import xgboost as xgb

            return np.asarray(self.model.predict(xgb.DMatrix(X)), dtype="float64")
        return np.asarray(self.model.predict(X), dtype="float64")


TASKS = ("regression", "classification", "categories")


def fit(
    family: str, X: pd.DataFrame, y: np.ndarray, hyperparams: dict[str, Any], seed: int, task: str = "regression"
) -> FittedModel:
    """Train one model deterministically. ``X`` holds float64 feature columns (NaN allowed). For ``classification``,
    ``y`` is 0 or 1 and the model gives the probability of 1 (used by ``tabular``, which also predicts and logs it)."""
    yes_no = task == "classification"
    X = X.astype("float64")
    y = np.asarray(y, dtype="float64")
    hp = dict(hyperparams)
    if family == "sklearn-linear":
        from sklearn.impute import SimpleImputer
        from sklearn.linear_model import LogisticRegression, Ridge
        from sklearn.pipeline import Pipeline
        from sklearn.preprocessing import StandardScaler

        alpha, intercept = float(hp["alpha"]), bool(hp["fit_intercept"])
        linear = (
            LogisticRegression(C=1 / alpha if alpha > 0 else np.inf, fit_intercept=intercept, max_iter=1000)
            if yes_no
            else Ridge(alpha=alpha, fit_intercept=intercept)
        )
        model = Pipeline(
            [
                ("impute", SimpleImputer(strategy="median", keep_empty_features=True)),
                ("scale", StandardScaler()),
                ("model", linear),
            ]
        ).fit(X, y)
    elif family == "random-forest":
        from sklearn.ensemble import RandomForestClassifier, RandomForestRegressor
        from sklearn.impute import SimpleImputer
        from sklearn.pipeline import Pipeline

        forest = RandomForestClassifier if yes_no else RandomForestRegressor
        model = Pipeline(
            [
                ("impute", SimpleImputer(strategy="median", keep_empty_features=True)),
                ("model", forest(random_state=seed, **hp)),
            ]
        ).fit(X, y)
    elif family == "lightgbm":
        import lightgbm as lgb

        rounds = int(hp.pop("num_boost_round"))
        params = {
            "objective": "binary" if yes_no else "regression",
            "seed": seed,
            "deterministic": True,
            "force_row_wise": True,
            "verbosity": -1,
            **hp,
        }
        model = lgb.train(params, lgb.Dataset(X, label=y, free_raw_data=False), num_boost_round=rounds)
    elif family == "xgboost":
        import xgboost as xgb

        rounds = int(hp.pop("num_boost_round"))
        objective = "binary:logistic" if yes_no else "reg:squarederror"
        params = {"objective": objective, "tree_method": "hist", "seed": seed, "verbosity": 0, **hp}
        model = xgb.train(params, xgb.DMatrix(X, label=y), num_boost_round=rounds)
    elif family == "catboost":
        from catboost import CatBoostClassifier, CatBoostRegressor

        boost, loss = (CatBoostClassifier, "Logloss") if yes_no else (CatBoostRegressor, "RMSE")
        model = boost(loss_function=loss, random_seed=seed, verbose=False, allow_writing_files=False, **hp).fit(X, y)
    elif family == "pytorch-mlp":
        from .torch_mlp import fit_mlp

        model, info = fit_mlp(X, y, hp, seed, yes_no)
        return FittedModel(family, model, list(X.columns), dict(hyperparams), info)
    else:
        raise ValueError(f"unknown model family {family!r}")
    return FittedModel(family, model, list(X.columns), dict(hyperparams))


def library_versions() -> dict[str, str]:
    out = {}
    for dist in (
        "mlflow-skinny", "scikit-learn", "lightgbm", "xgboost-cpu", "catboost", "torch", "tabicl", "numpy", "pandas",
        "skops",
    ):  # fmt: skip
        try:
            out[dist] = version(dist)
        except Exception:  # noqa: BLE001,S112 — a missing optional library is just not reported
            continue
    return out


def pip_requirements(family: str) -> list[str]:
    v = library_versions()
    reqs = [f"mlflow-skinny=={v['mlflow-skinny']}", f"numpy=={v['numpy']}", f"pandas=={v['pandas']}"]
    extra = {
        "sklearn-linear": ["scikit-learn", "skops"],
        "random-forest": ["scikit-learn", "skops"],
        "lightgbm": ["lightgbm"],
        "xgboost": ["xgboost-cpu"],
        "catboost": ["catboost"],
        "pytorch-mlp": ["torch"],
        "tabicl": ["tabicl", "torch"],
    }[family]
    # A local version label (2.15.0+cpu) names the wheel variant; the model runs on any torch 2.15.0 build.
    return reqs + [f"{d}=={v[d].split('+')[0]}" for d in extra if d in v]


def log_model(fm: FittedModel, input_example: pd.DataFrame, signature: Any) -> Any:
    """Log the model to the active MLflow run under ``model``; returns the ModelInfo."""
    import mlflow

    kw = {
        "name": "model",
        "signature": signature,
        "input_example": input_example,
        "pip_requirements": pip_requirements(fm.family),
    }
    if fm.family == "sklearn-linear":
        # numpy.dtype: stored by SimpleImputer; a plain type descriptor.
        return mlflow.sklearn.log_model(fm.model, skops_trusted_types=["numpy.dtype"], **kw)
    if fm.family == "random-forest":
        # skops refuses tree node storage by default (out-of-range node indices crash predict). These files are
        # produced by this pipeline and only engineers can write MLflow artifacts (who can run code anyway).
        return mlflow.sklearn.log_model(fm.model, skops_trusted_types=["sklearn.tree._tree.Tree", "numpy.dtype"], **kw)
    if fm.family == "lightgbm":
        return mlflow.lightgbm.log_model(fm.model, **kw)
    if fm.family == "xgboost":
        return mlflow.xgboost.log_model(fm.model, model_format="ubj", **kw)
    if fm.family == "catboost":
        return mlflow.catboost.log_model(fm.model, **kw)
    if fm.family == "pytorch-mlp":
        from .torch_mlp import log_mlp

        return log_mlp(fm.model, **kw)
    raise ValueError(fm.family)
