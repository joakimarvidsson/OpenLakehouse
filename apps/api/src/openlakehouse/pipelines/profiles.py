"""What pipelines that put many figures of one thing in a row have in common: ranks, and the things most like it
(counties in ADR-0188, companies in ADR-0198)."""

from __future__ import annotations

from typing import Any

import numpy as np
import pyarrow as pa


def places_sql(things: str) -> str:
    """The columns ``best_rank``, ``worst_rank`` and ``standing`` for rows ``r`` with figure and value, and ``a`` with
    the end that is ``better`` ('high', 'low' or empty). ``things`` is the column with how many have a value.

    Which end is the good one stands in the row itself: read as "1 is the best", a rank by value turns the state with
    the most uninsured people into the one with the fewest."""
    top, bottom = (f"rank() OVER (PARTITION BY r.figure ORDER BY r.value {way})::INT" for way in ("DESC", "ASC"))
    same = "count(*) OVER (PARTITION BY r.figure, r.value)"  # Many countries have no satellite: not special.
    high, low = (
        f"CASE a.better WHEN 'high' THEN '{h}' WHEN 'low' THEN '{w}' ELSE '{v}' END"
        for h, w, v in (("best", "worst", "highest"), ("worst", "best", "lowest"))
    )
    return f"""
CASE a.better WHEN 'high' THEN {top} WHEN 'low' THEN {bottom} END AS best_rank,
CASE a.better WHEN 'high' THEN {bottom} WHEN 'low' THEN {top} END AS worst_rank,
CASE WHEN {top} = 1 THEN {high} WHEN {bottom} = 1 THEN {low}
     WHEN {top} <= {bottom} THEN 'number ' || {top} || ' from the ' || {high}
     ELSE 'number ' || {bottom} || ' from the ' || {low} END || ' of ' || r.{things}
  || CASE WHEN {same} > 1 THEN ', with ' || ({same} - 1) || ' equal' ELSE '' END AS standing"""


def place_columns(thing: str, text: object, number: object) -> list[tuple[str, object, str]]:
    """What ``places_sql`` gives, for the schema of a table."""
    return [
        ("best_rank", number, f"1 is the best {thing}. Empty where neither high nor low is better"),
        ("worst_rank", number, f"1 is the worst {thing}. Empty where neither high nor low is better"),
        (
            "standing",
            text,
            "Place in words: 'best of 51', 'number 3 from the worst of 51', or 'highest of 51' where no end is better. "
            "'lowest of 217, with 129 equal' is nothing special",
        ),
    ]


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
