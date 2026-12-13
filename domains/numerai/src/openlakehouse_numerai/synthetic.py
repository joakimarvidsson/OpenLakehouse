"""Deterministic synthetic generator with the shape of Numerai Classic tournament data (ADR-0023).

No Numerai data is bundled, downloaded or redistributed. The layout mirrors the public Numerai Classic
tables only as far as the pipeline needs:

* ``id``         stock identifier, stable across eras (string)
* ``era``        weekly era, zero-padded four digits (``"0001"``, ``"0002"``, ...)
* ``data_type``  ``train`` | ``validation`` | ``live``; live eras carry no target
* ``feature_*``  floats in [0, 1] on a 0.25 grid (Numerai's feature encoding)
* ``target``     rank-based label in [0, 1] on a 0.25 grid; null on live eras

A few randomly chosen features drive the label, plus noise, so a model can learn a small cross-sectional
signal. Identical arguments always produce identical output. ``corrupt=True`` also injects deliberate bad
rows (re-delivered duplicates, out-of-range features, null era, unknown data type, missing label) so the
validation, quarantine and de-duplication steps are exercised.
"""

from __future__ import annotations

import numpy as np
import pyarrow as pa

DATA_TYPES = ("train", "validation", "live")
MAX_FEATURES = 1000
N_INFORMATIVE = 5
_GRID = np.array([0.0, 0.25, 0.5, 0.75, 1.0])


def feature_names(n_features: int) -> list[str]:
    if not 1 <= n_features <= MAX_FEATURES:
        raise ValueError(f"n_features must be between 1 and {MAX_FEATURES}")
    return [f"feature_{i:03d}" for i in range(1, n_features + 1)]


def era_label(index: int) -> str:
    return f"{index:04d}"


def raw_fields(n_features: int) -> list[tuple[str, pa.DataType]]:
    """Column names and Arrow types of one delivered batch (no ingestion metadata)."""
    return [
        ("id", pa.string()),
        ("era", pa.string()),
        ("data_type", pa.string()),
        *[(f, pa.float64()) for f in feature_names(n_features)],
        ("target", pa.float64()),
    ]


def raw_schema(n_features: int) -> pa.Schema:
    return pa.schema(raw_fields(n_features))


def generate(
    *,
    n_stocks: int = 50,
    n_eras: int = 40,
    n_live_eras: int = 2,
    n_features: int = 20,
    seed: int = 42,
    corrupt: bool = True,
) -> pa.Table:
    """Synthetic tournament rows: ``n_stocks`` per era over ``n_eras`` eras, the last ``n_live_eras`` unlabelled."""
    if n_stocks < 2:
        raise ValueError("n_stocks must be at least 2 (ranks need a cross-section)")
    if n_eras < 2:
        raise ValueError("n_eras must be at least 2")
    if not 0 <= n_live_eras < n_eras - 1:
        raise ValueError("n_live_eras must leave at least two labelled eras")
    names = feature_names(n_features)
    rng = np.random.default_rng(seed)
    n_labelled = n_eras - n_live_eras
    n_validation = max(1, round(0.2 * n_labelled))
    data_type = ["train"] * (n_labelled - n_validation) + ["validation"] * n_validation + ["live"] * n_live_eras

    # Features on the 0.25 grid, drawn per era and stock.
    x = _GRID[rng.integers(0, len(_GRID), size=(n_eras, n_stocks, n_features))]
    informative = rng.choice(n_features, size=min(N_INFORMATIVE, n_features), replace=False)
    weights = rng.normal(0.0, 1.0, size=len(informative))
    latent = (x[:, :, informative] - 0.5) @ weights + rng.normal(0.0, 0.6, size=(n_eras, n_stocks))
    # Rank within each era, then quantise to the 0.25 grid (Numerai-style rank target).
    order = np.argsort(np.argsort(latent, axis=1), axis=1) / (n_stocks - 1)
    target = np.round(order * 4) / 4
    labelled = np.array([t != "live" for t in data_type])

    ids: list[str] = []
    eras: list[str] = []
    types: list[str] = []
    feats: dict[str, list[float]] = {f: [] for f in names}
    targets: list[float | None] = []
    for e in range(n_eras):
        for s in range(n_stocks):
            ids.append(f"n{s:05d}")
            eras.append(era_label(e + 1))
            types.append(data_type[e])
            for j, f in enumerate(names):
                feats[f].append(float(x[e, s, j]))
            targets.append(float(target[e, s]) if labelled[e] else None)
    cols: dict[str, pa.Array] = {
        "id": pa.array(ids, pa.string()),
        "era": pa.array(eras, pa.string()),
        "data_type": pa.array(types, pa.string()),
    }
    cols.update({f: pa.array(feats[f], pa.float64()) for f in names})
    cols["target"] = pa.array(targets, pa.float64())
    table = pa.table(cols, schema=raw_schema(n_features))
    return _corrupt(table, seed, n_features) if corrupt else table


def _corrupt(t: pa.Table, seed: int, n_features: int) -> pa.Table:
    rng = np.random.default_rng(seed + 1)
    rows = t.to_pylist()
    names = feature_names(n_features)
    picks = rng.choice(len(rows), size=max(5, len(rows) // 100), replace=False)
    extra: list[dict] = []
    for j, idx in enumerate(picks):
        r = rows[idx]
        kind = j % 5
        if kind == 0:  # re-delivered duplicate of a good row
            extra.append(dict(r))
        elif kind == 1:  # feature outside [0, 1]
            r[names[j % len(names)]] = 1.25 if j % 2 else -0.25
        elif kind == 2:  # no era
            r["era"] = None
        elif kind == 3:  # unknown data type
            r["data_type"] = "holdout"
        else:  # labelled row without its target
            r["data_type"] = "train"
            r["target"] = None
    return pa.Table.from_pylist(rows + extra, schema=t.schema)
