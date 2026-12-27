"""PyTorch training adapter (ADR-0040): a multilayer perceptron regressor for tabular features, on CPU or a CUDA GPU.

On CPU, training is bit-for-bit reproducible for a given seed (deterministic algorithms, seeded shuffling, a fixed
thread count). On a GPU it is seeded but not guaranteed identical across runs or hardware.
"""

from __future__ import annotations

import json
import tempfile
import threading
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

DEVICES = ("auto", "cpu", "cuda")
_lock = threading.Lock()  # torch's thread count and determinism flags are process-wide


def devices() -> dict[str, Any]:
    """What PyTorch can use in this process: version, CUDA availability and device names."""
    try:
        import torch
    except ImportError:  # pragma: no cover — torch is a dependency of this package
        return {"torch": None, "cuda_available": False, "cuda_version": None, "devices": []}
    cuda = bool(torch.cuda.is_available())
    names = [torch.cuda.get_device_name(i) for i in range(torch.cuda.device_count())] if cuda else []
    return {"torch": torch.__version__, "cuda_available": cuda, "cuda_version": torch.version.cuda, "devices": names}


def resolve_device(requested: str) -> str:
    if requested not in DEVICES:
        raise ValueError(f"device must be one of {', '.join(DEVICES)}")
    cuda = devices()["cuda_available"]
    if requested == "cuda" and not cuda:
        raise ValueError("device=cuda was requested but no CUDA GPU is visible to this process")
    if requested == "auto":
        return "cuda" if cuda else "cpu"
    return requested


def fit_mlp(
    X: pd.DataFrame, y: np.ndarray, hp: dict[str, Any], seed: int, yes_no: bool = False
) -> tuple[Any, dict[str, Any]]:
    """Train the MLP (``yes_no``: ``y`` is 0 or 1 and the network gives the log odds).
    Returns the TorchMLP model (from_state) and run info (the device used)."""
    import torch

    from .torch_pyfunc import TorchMLP, build_network

    device = resolve_device(str(hp["device"]))
    a = X.to_numpy(dtype="float64", copy=True)
    median = np.nan_to_num(np.nanmedian(a, axis=0), nan=0.0) if len(a) else np.zeros(a.shape[1])
    nan = np.isnan(a)
    a[nan] = np.take(median, np.nonzero(nan)[1])
    mean = a.mean(axis=0)
    scale = a.std(axis=0)
    scale[~(scale > 0)] = 1.0
    y = np.asarray(y, dtype="float64")
    # For yes/no the network starts from the log odds of the average and learns the difference.
    share = float(np.clip(y.mean(), 1e-6, 1 - 1e-6))
    y_mean = float(np.log(share / (1 - share))) if yes_no else float(y.mean())
    y_scale = 1.0 if yes_no else float(y.std()) or 1.0
    functional = torch.nn.functional

    def loss_of(out: Any, truth: Any) -> Any:
        if yes_no:
            return functional.binary_cross_entropy_with_logits(out + y_mean, truth)
        return functional.mse_loss(out, truth)

    config = {
        "features": list(X.columns),
        "hidden_layers": int(hp["hidden_layers"]),
        "hidden_units": int(hp["hidden_units"]),
        "median": median.tolist(),
        "mean": mean.tolist(),
        "scale": scale.tolist(),
        "y_mean": y_mean,
        "y_scale": y_scale,
    }
    xs = torch.from_numpy(((a - mean) / scale).astype("float32"))
    ys = torch.from_numpy((y if yes_no else (y - y_mean) / y_scale).astype("float32"))
    with _lock:
        threads, det = torch.get_num_threads(), torch.are_deterministic_algorithms_enabled()
        try:
            torch.set_num_threads(int(hp["num_threads"]))
            torch.use_deterministic_algorithms(device == "cpu")
            torch.manual_seed(seed)
            net = build_network(xs.shape[1], config["hidden_layers"], config["hidden_units"]).to(device)
            lr, decay = float(hp["learning_rate"]), float(hp["weight_decay"])
            opt = torch.optim.Adam(net.parameters(), lr=lr, weight_decay=decay)
            gen = torch.Generator().manual_seed(seed)
            xs_d, ys_d = xs.to(device), ys.to(device)
            batch = max(1, int(hp["batch_size"]))
            net.train()
            for _ in range(int(hp["epochs"])):
                order = torch.randperm(len(xs), generator=gen).to(device)
                for i in range(0, len(xs), batch):
                    idx = order[i : i + batch]
                    opt.zero_grad()
                    loss = loss_of(net(xs_d[idx]).squeeze(-1), ys_d[idx])
                    loss.backward()
                    opt.step()
            state = {k: v.detach().to("cpu") for k, v in net.state_dict().items()}
        finally:
            torch.set_num_threads(threads)
            torch.use_deterministic_algorithms(det)
    info = {"device": device}
    if device == "cuda":
        info["cuda_device"] = torch.cuda.get_device_name(0)
    return TorchMLP.from_state(config, state), info


def log_mlp(model: Any, **kw: Any) -> Any:
    """Log as an MLflow model from code: the self-contained torch_pyfunc.py, a state_dict and a JSON config."""
    import mlflow
    import torch

    from . import torch_pyfunc

    with tempfile.TemporaryDirectory() as d:
        weights, config = Path(d) / "weights.pt", Path(d) / "config.json"
        torch.save(model.net.state_dict(), weights)
        config.write_text(json.dumps(model.config), encoding="utf-8")
        return mlflow.pyfunc.log_model(
            python_model=torch_pyfunc.__file__,
            artifacts={"weights": str(weights), "config": str(config)},
            **kw,
        )
