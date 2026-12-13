"""Helpers shared by the ML unit tests (kept out of conftest.py so tests can import them by a unique name)."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd


class FakeContext:
    """In-memory StepContext backed by a local SQLite/filesystem Iceberg catalog."""

    def __init__(self, catalog: Any, params: dict[str, Any], pipeline: str = "train_tabular", run_id: str = "r1"):
        self.catalog, self.params, self.pipeline, self.run_id = catalog, params, pipeline, run_id
        self.logs: list[tuple[str, str]] = []
        self.checks: list[dict[str, Any]] = []
        self.edges: list[tuple[list[str], list[str]]] = []

    def sql(self, query: str):  # pragma: no cover — ML pipelines read through the catalog
        raise NotImplementedError

    def log(self, message: str, level: str = "INFO") -> None:
        self.logs.append((level, message))

    def quality(self, table, check, passed, observed=None, expected=None, warn_only=False) -> bool:
        self.checks.append({"table": table, "check": check, "passed": passed, "observed": observed})
        return passed

    def lineage(self, sources: list[str], targets: list[str]) -> None:
        self.edges.append((sources, targets))


def synthetic_features(n_symbols: int = 8, n_days: int = 90, seed: int = 7) -> pd.DataFrame:
    """Tiny feature table shaped like gld_markets.fct_daily_features with a learnable label."""
    rng = np.random.default_rng(seed)
    days = pd.bdate_range("2024-01-01", periods=n_days).date
    rows = []
    for i in range(n_symbols):
        f1 = rng.normal(size=n_days)
        f2 = rng.normal(size=n_days)
        noise = rng.normal(scale=0.5, size=n_days)
        target = 0.8 * f1 - 0.3 * f2 + noise
        for d in range(n_days):
            rows.append(
                {
                    "symbol": f"S{i:02d}",
                    "trade_date": days[d],
                    "close": 100.0 + i + d * 0.1,
                    "ret_1d": float(f1[d]),
                    "vol_20d": None if d < 3 else float(f2[d]),
                    "target_ret_fwd_5d": None if d >= n_days - 5 else float(target[d]),
                }
            )
    return pd.DataFrame(rows)
