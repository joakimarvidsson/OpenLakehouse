"""TabICL, an open model that was trained on millions of tables before it saw this one (ADR-0177).

It is not trained here. The model is its published weights together with a sample of the table's rows: it reads those
rows whenever it answers, the way a language model reads examples in a question. This module fetches the weights, one
fixed version whose checksum is known, and draws the sample; ``tabular_pyfunc`` answers with them.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pandas as pd
from openlakehouse.config import get_settings

SCORED_ROWS = 20_000  # rows that the result is measured on, and
SHUFFLED_ROWS = 1_000  # rows for what each column adds: every answer costs far more than one of a tree
_lock = threading.Lock()


@dataclass(frozen=True)
class Weights:
    file: str
    size: int
    sha256: str


WEIGHTS = {
    "classification": Weights(
        "tabicl-classifier-v2-20260212.ckpt",
        110_368_038,
        "bdc7dbd5e4ff21f8f0456fcf90c6b7cdf72dbea960f2d05b19bec19f9b3d4ed0",  # pragma: allowlist secret
    ),
    "regression": Weights(
        "tabicl-regressor-v2-20260212.ckpt",
        114_324_594,
        "0db9cb538f114e79026bf08f45f41ad8dd7ad2de2aaca9a5ca8cd3bd9748ae7a",  # pragma: allowlist secret
    ),
}


def _sha256(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def weights(task: str) -> Path:
    """The file with the published weights, downloaded the first time. A file with other content is never used."""
    s, w = get_settings(), WEIGHTS[task]
    folder = Path(s.tabicl_weights_dir or s.data_dir / "weights")
    path = folder / w.file
    with _lock:
        if path.is_file() and path.stat().st_size == w.size and _sha256(path) == w.sha256:
            return path
        url = f"{s.tabicl_weights_url.rstrip('/')}/{w.file}"
        by_hand = f"Or put the file {w.file} into {folder} yourself"
        part = None
        try:
            folder.mkdir(parents=True, exist_ok=True)
            handle, name = tempfile.mkstemp(dir=folder, suffix=".part")
            part, digest, size = Path(name), hashlib.sha256(), 0
            with os.fdopen(handle, "wb") as out, httpx.stream("GET", url, follow_redirects=True, timeout=60) as r:
                r.raise_for_status()
                for block in r.iter_bytes(1 << 20):
                    size += len(block)
                    if size > w.size:
                        break
                    digest.update(block)
                    out.write(block)
            if digest.hexdigest() != w.sha256 or size != w.size:
                raise ValueError(f"{url} did not give the published weights (wrong checksum). Try again. {by_hand}")
            part.replace(path)
        except (httpx.HTTPError, OSError) as e:
            why = str(e).split("\n")[0] or type(e).__name__
            raise ValueError(f"The weights of TabICL could not be fetched from {url}: {why}. {by_hand}") from e
        finally:
            if part is not None:
                part.unlink(missing_ok=True)
    return path


def sample(X: pd.DataFrame, y: np.ndarray, rows: int, seed: int) -> tuple[pd.DataFrame, np.ndarray]:
    """At most ``rows`` rows in their own order; for yes/no both answers stay in, however rare one is."""
    if len(X) <= rows:
        return X, y
    rng = np.random.default_rng(seed)
    keep = rng.choice(len(X), rows, replace=False)
    for value in np.unique(y) if len(np.unique(y)) == 2 else ():
        if not (y[keep] == value).any():
            keep[0 if value == 0 else 1] = np.flatnonzero(y == value)[0]
    keep = np.sort(keep)
    return X.iloc[keep], y[keep]


def fit_context(
    X: pd.DataFrame, y: np.ndarray, hp: dict[str, Any], seed: int, task: str
) -> tuple[Any, dict[str, Any], dict[str, Any]]:
    """The model, the settings to store with it, and facts for the run."""
    from .tabular_pyfunc import tabicl_model
    from .torch_mlp import resolve_device

    device = resolve_device(str(hp["device"]))
    X, y = sample(X, y, int(hp["context_rows"]), seed)
    config = {
        "n_estimators": int(hp["n_estimators"]),
        "num_threads": int(hp["num_threads"]),
        "seed": seed,
        "device": str(hp["device"]),
        "features": list(X.columns),
    }
    path = weights(task)
    context = {"X": X.to_numpy("float32"), "y": y.astype("float64")}
    native = {**context, "weights": str(path), "model": tabicl_model(config, task, context, str(path))}
    return native, config, {"device": device, "context_rows": len(X), "weights_sha256": WEIGHTS[task].sha256}
