"""A yes/no model, any model with text columns, any TabICL model and models that choose one of several labels
(ADR-0183), as an MLflow model from code (ADR-0173).

MLflow copies this file into the logged model and runs it on load, so it imports nothing of the platform. A text value
is replaced by the average of the target among the rows with that value (learned in training, kept as JSON), so every
model family can use text. The model itself is stored in the family's own format; nothing is unpickled.
"""

from __future__ import annotations

import json
import threading
from typing import Any

import numpy as np
import pandas as pd
from mlflow.models import set_model
from mlflow.pyfunc import PythonModel

FILES = {
    "lightgbm": "model.txt",
    "xgboost": "model.ubj",
    "catboost": "model.cbm",
    "sklearn-linear": "model.skops",
    "random-forest": "model.skops",
    "pytorch-mlp": "model.npz",
    "tabicl": "context.npz",
}
CHUNK = 2000  # rows that TabICL answers at a time: they all share memory with the rows it reads
_tabicl = threading.Lock()  # it sets the number of threads of the whole process
TRUSTED = ["numpy.dtype", "sklearn.tree._tree.Tree"]


def tabicl_model(c: dict[str, Any], task: str, context: dict[str, np.ndarray], weights: str) -> Any:
    """TabICL (ADR-0177) after it has read the rows of ``context``, which it keeps in memory."""
    import torch
    from tabicl import TabICLClassifier, TabICLRegressor

    device = c["device"]
    if device == "auto":
        device = "cuda" if torch.cuda.is_available() else "cpu"
    model = (TabICLClassifier if task == "classification" else TabICLRegressor)(
        n_estimators=c["n_estimators"],
        kv_cache="kv",
        model_path=weights,
        allow_auto_download=False,
        device=device,
        random_state=c["seed"],
        n_jobs=c["num_threads"],
    )
    y = context["y"].astype("int64") if task == "classification" else context["y"]
    with _tabicl:
        return model.fit(context["X"], y)


def load_native(family: str, task: str, path: str) -> Any:
    if family == "lightgbm":
        import lightgbm as lgb

        return lgb.Booster(model_file=path)
    if family == "xgboost":
        import xgboost as xgb

        return xgb.Booster(model_file=path)
    if family == "catboost":
        from catboost import CatBoostClassifier, CatBoostRegressor

        return (CatBoostClassifier() if task == "classification" else CatBoostRegressor()).load_model(path)
    if family == "pytorch-mlp":
        with np.load(path, allow_pickle=False) as f:
            return {k: f[k] for k in f.files}
    import skops.io

    return skops.io.load(path, trusted=TRUSTED)


def save_native(family: str, model: Any, path: str) -> None:
    if family == "tabicl":
        np.savez_compressed(path, X=model["X"], y=model["y"])
        return
    if family == "pytorch-mlp":
        np.savez(path, **model)
    elif family in ("sklearn-linear", "random-forest"):
        import skops.io

        skops.io.dump(model, path)
    else:
        model.save_model(path)


def _mlp(c: dict[str, Any], weights: dict[str, np.ndarray], X: pd.DataFrame) -> np.ndarray:
    a = X[c["features"]].to_numpy("float64", copy=True)
    a = np.where(np.isnan(a), np.asarray(c["median"]), a)
    h = ((a - np.asarray(c["mean"])) / np.asarray(c["scale"])).astype("float32")
    layers = sorted({int(k.split(".")[0]) for k in weights})
    for i in layers:
        h = h @ weights[f"{i}.weight"].T + weights[f"{i}.bias"]
        if i != layers[-1]:
            h = np.maximum(h, 0)
    return h[:, 0].astype("float64") * float(c["y_scale"]) + float(c["y_mean"])


class TabularModel(PythonModel):
    """``config``: family, task, base (average of the target), columns ``[{name, levels, missing}]`` where ``levels`` is
    null for a number, and the settings of the network under ``mlp`` or of TabICL under ``tabicl``.

    For the task ``categories`` it has ``labels`` and ``parts``: one yes/no model for each label. Their chances are
    brought to a sum of 1, and ``predict`` gives a table with one column for each label."""

    config: dict[str, Any]
    native: Any

    @classmethod
    def of(cls, config: dict[str, Any], native: Any) -> TabularModel:
        m = cls()
        m.config, m.native = config, native
        return m

    def load_context(self, context: Any) -> None:
        with open(context.artifacts["config"], encoding="utf-8") as f:
            self.config = json.load(f)
        files = context.artifacts
        if self.config["task"] == "categories":
            self.native = [
                self._load(c, files[f"model_{i}"], files.get("weights")) for i, c in enumerate(self.config["parts"])
            ]
        else:
            self.native = self._load(self.config, files["model"], files.get("weights"))

    @staticmethod
    def _load(config: dict[str, Any], path: str, weights: str | None) -> Any:
        if config["family"] == "tabicl":
            with np.load(path, allow_pickle=False) as f:
                rows = {k: f[k] for k in f.files}
            return {"model": tabicl_model(config["tabicl"], config["task"], rows, str(weights))}
        return load_native(config["family"], config["task"], path)

    def encode(self, X: pd.DataFrame) -> pd.DataFrame:
        out = {}
        for c in self.config["columns"]:
            v = X[c["name"]]
            if c["levels"] is None:
                out[c["name"]] = v.astype("float64")
            else:  # a value that training never saw says nothing: the average of all rows
                rate = v.map(c["levels"]).astype("float64").fillna(self.config["base"])
                out[c["name"]] = rate.mask(v.isna(), c["missing"])
        return pd.DataFrame(out, index=X.index)

    def predict_encoded(self, Z: pd.DataFrame) -> np.ndarray:
        family, yes_no = self.config["family"], self.config["task"] == "classification"
        if family == "pytorch-mlp":
            raw = _mlp(self.config["mlp"], self.native, Z)
            return 1 / (1 + np.exp(-raw)) if yes_no else raw
        if family == "tabicl":
            model, parts = self.native["model"], []
            for i in range(0, len(Z), CHUNK):
                rows = Z.iloc[i : i + CHUNK].to_numpy("float32")
                with _tabicl:
                    parts.append(model.predict_proba(rows)[:, 1] if yes_no else model.predict(rows))
            return np.concatenate(parts).astype("float64") if parts else np.empty(0)
        if family == "xgboost":
            import xgboost as xgb

            return np.asarray(self.native.predict(xgb.DMatrix(Z)), dtype="float64")
        if yes_no and family != "lightgbm":
            return np.asarray(self.native.predict_proba(Z), dtype="float64")[:, 1]
        return np.asarray(self.native.predict(Z), dtype="float64")

    def predict(self, context: Any, model_input: pd.DataFrame, params: dict[str, Any] | None = None) -> Any:
        X = pd.DataFrame(model_input)
        if self.config["task"] != "categories":
            return self.predict_encoded(self.encode(X))
        chances = np.column_stack([m.predict_encoded(m.encode(X)) for m in self.parts()])
        chances = np.clip(chances, 1e-9, 1)
        return pd.DataFrame(chances / chances.sum(axis=1, keepdims=True), columns=self.config["labels"], index=X.index)

    def parts(self) -> list[TabularModel]:
        """The yes/no model of each label."""
        return [TabularModel.of(c, n) for c, n in zip(self.config["parts"], self.native, strict=True)]


set_model(TabularModel())
