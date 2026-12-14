"""PyTorch MLP regressor as an MLflow model from code (ADR-0040).

MLflow copies this file into the logged model and runs it on load, so it is self-contained (torch, numpy, pandas
and MLflow only). Weights are a ``state_dict`` loaded with ``torch.load(weights_only=True)`` and preprocessing
statistics are JSON: loading a registered model never unpickles arbitrary objects.
"""

from __future__ import annotations

import json
from typing import Any

import numpy as np
import pandas as pd
import torch
from mlflow.models import set_model
from mlflow.pyfunc import PythonModel


def build_network(n_in: int, hidden_layers: int, hidden_units: int) -> torch.nn.Sequential:
    layers: list[torch.nn.Module] = []
    width = n_in
    for _ in range(hidden_layers):
        layers += [torch.nn.Linear(width, hidden_units), torch.nn.ReLU()]
        width = hidden_units
    layers.append(torch.nn.Linear(width, 1))
    return torch.nn.Sequential(*layers)


class TorchMLP(PythonModel):
    """Median imputation, standardisation, an MLP, and the target scaled back."""

    config: dict[str, Any]
    net: torch.nn.Sequential

    @classmethod
    def from_state(cls, config: dict[str, Any], state: dict[str, torch.Tensor]) -> TorchMLP:
        m = cls()
        m._init(config, state)
        return m

    def _init(self, config: dict[str, Any], state: dict[str, torch.Tensor]) -> None:
        self.config = config
        self.net = build_network(len(config["features"]), int(config["hidden_layers"]), int(config["hidden_units"]))
        self.net.load_state_dict(state)
        self.net.eval()

    def load_context(self, context: Any) -> None:
        with open(context.artifacts["config"], encoding="utf-8") as f:
            config = json.load(f)
        state = torch.load(context.artifacts["weights"], map_location="cpu", weights_only=True)
        self._init(config, state)

    def transform(self, X: pd.DataFrame) -> np.ndarray:
        c = self.config
        a = X[c["features"]].to_numpy(dtype="float64", copy=True)
        nan = np.isnan(a)
        if nan.any():
            a[nan] = np.take(np.asarray(c["median"], dtype="float64"), np.nonzero(nan)[1])
        return (a - np.asarray(c["mean"], dtype="float64")) / np.asarray(c["scale"], dtype="float64")

    def predict_frame(self, X: pd.DataFrame) -> np.ndarray:
        a = torch.from_numpy(self.transform(X).astype("float32"))
        with torch.no_grad():
            out = self.net.to("cpu")(a).squeeze(-1).double().numpy()
        return out * float(self.config["y_scale"]) + float(self.config["y_mean"])

    def predict(self, context: Any, model_input: pd.DataFrame, params: dict[str, Any] | None = None) -> np.ndarray:
        return self.predict_frame(pd.DataFrame(model_input))


set_model(TorchMLP())
