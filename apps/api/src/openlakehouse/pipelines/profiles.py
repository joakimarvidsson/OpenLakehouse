"""What pipelines that put many figures of one thing in a row have in common: ranks, and the things most like it
(counties in ADR-0188, companies in ADR-0198)."""

from __future__ import annotations

from typing import Any

import numpy as np
import pyarrow as pa


def similar(
    codes: list[str], ranks: np.ndarray, *, key: str, other: str, neighbours: int, in_common: int, share: float = 0
) -> pa.Table:
    """The nearest by percentile. ``ranks`` has a row for each code and a column for each figure, with NaN where a
    figure is not known: only what both have counts, as the root of the mean square, and that has to be ``in_common``
    figures and this ``share`` of the figures of the first. Columns: ``key``,
    ``place_in_list``, ``other``, ``difference`` and ``figures`` (how many both have)."""
    known = ~np.isnan(ranks)
    values = np.where(known, ranks, 0.0)
    out: dict[str, list[Any]] = {k: [] for k in (key, "place_in_list", other, "difference", "figures")}
    for i, code in enumerate(codes):
        both = known & known[i]
        count = both.sum(axis=1)
        squares = (((values - values[i]) ** 2) * both).sum(axis=1)
        far = np.where(count >= max(in_common, share * known[i].sum()), np.sqrt(squares / np.maximum(count, 1)), np.inf)
        far[i] = np.inf
        # Sorted by difference, then by code, so that a second run gives the same.
        nearest = np.lexsort((np.arange(len(codes)), far))[:neighbours]
        for place, j in enumerate((j for j in nearest if np.isfinite(far[j])), 1):
            for name, value in zip(out, (code, place, codes[j], round(float(far[j]), 2), int(count[j])), strict=True):
                out[name].append(value)
    text = {key: pa.string(), other: pa.string()}  # also when there is nothing to compare
    kinds = text | {"place_in_list": pa.int32(), "difference": pa.float64(), "figures": pa.int32()}
    return pa.table({name: pa.array(column, kinds[name]) for name, column in out.items()})
