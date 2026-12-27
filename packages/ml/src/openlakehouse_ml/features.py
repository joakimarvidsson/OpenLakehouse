"""Feature retrieval with point-in-time correctness.

:func:`point_in_time_join` attaches to every label row the most recent feature row of the same entity that
was *available* at the label's timestamp: ``feature_time + availability_lag <= label_time`` (or ``<`` with
``inclusive=False``). Feature rows from the future of a label are never used, whatever the order of the
inputs, so a model trained on the result cannot see information it would not have had at prediction time.

:func:`select_feature_columns` picks the model inputs of a feature table and refuses label-like columns.
"""

from __future__ import annotations

import datetime as dt

import pandas as pd

LABEL_PREFIXES = ("target_", "label_", "y_")


def _as_timestamp(s: pd.Series) -> pd.Series:
    out = pd.to_datetime(s, utc=True).astype("datetime64[ns, UTC]")  # one resolution for merge_asof
    if out.isna().any():
        raise ValueError(f"column {s.name!r} has null or unparseable timestamps")
    return out


def point_in_time_join(
    labels: pd.DataFrame,
    features: pd.DataFrame,
    *,
    entity: str,
    label_time: str,
    feature_time: str,
    availability_lag: dt.timedelta | pd.Timedelta = pd.Timedelta(0),
    tolerance: dt.timedelta | pd.Timedelta | None = None,
    inclusive: bool = True,
    feature_columns: list[str] | None = None,
) -> pd.DataFrame:
    """Join ``features`` to ``labels`` as of each label's time, per entity, without future leakage.

    * ``availability_lag``: delay between a feature row's timestamp and the moment it can be used (e.g. data
      published the next morning: one day).
    * ``tolerance``: ignore feature rows older than this (their columns become null).
    * ``inclusive``: whether a feature row available exactly at the label time may be used.

    Returns the label rows in their original order with the selected feature columns appended and
    ``<feature_time>`` renamed to ``feature_<feature_time>`` (null when no feature row qualified).
    """
    for col, frame, what in ((entity, labels, "labels"), (entity, features, "features")):
        if col not in frame.columns:
            raise ValueError(f"{what} has no column {col!r}")
    if label_time not in labels.columns:
        raise ValueError(f"labels has no column {label_time!r}")
    if feature_time not in features.columns:
        raise ValueError(f"features has no column {feature_time!r}")
    lag = pd.Timedelta(availability_lag)
    if lag < pd.Timedelta(0):
        raise ValueError("availability_lag must be >= 0")
    cols = feature_columns or [c for c in features.columns if c not in (entity, feature_time)]
    clash = [c for c in cols if c in labels.columns]
    if clash:
        raise ValueError(f"feature columns also present in labels: {clash}")

    left = labels.copy()
    left["__row"] = range(len(left))
    left["__t"] = _as_timestamp(left[label_time])
    right = features[[entity, feature_time, *cols]].copy()
    right["__t"] = _as_timestamp(right[feature_time]) + lag
    right = right.rename(columns={feature_time: f"feature_{feature_time}"})
    left = left.sort_values(["__t", "__row"], kind="mergesort")
    right = right.sort_values(["__t", entity], kind="mergesort")
    merged = pd.merge_asof(
        left,
        right,
        on="__t",
        by=entity,
        direction="backward",
        allow_exact_matches=inclusive,
        tolerance=None if tolerance is None else pd.Timedelta(tolerance),
    )
    merged = merged.sort_values("__row", kind="mergesort").drop(columns=["__row", "__t"])
    return merged.reset_index(drop=True)


def select_feature_columns(
    columns: dict[str, str],
    *,
    target: str,
    exclude: list[str],
    requested: list[str] | None = None,
) -> list[str]:
    """Feature columns from ``{name: arrow type string}``: the ``requested`` list (numbers, yes/no and text), or every
    numeric column.

    The target, the excluded (identifier/time) columns and label-like columns (``target_*``, ``label_*``,
    ``y_*``) are never features."""
    banned = {target, *exclude}
    if requested:
        unknown = [c for c in requested if c not in columns]
        if unknown:
            raise ValueError(f"unknown feature columns: {unknown}")
        bad = [c for c in requested if c in banned or c.startswith(LABEL_PREFIXES)]
        if bad:
            raise ValueError(f"columns cannot be features (target, identifier or label-like): {bad}")
        other = [c for c in requested if not _numeric(columns[c]) and not is_text(columns[c])]
        if other:
            raise ValueError(f"feature columns must be numeric or text: {other}")
        return list(dict.fromkeys(requested))
    out = [c for c, t in columns.items() if c not in banned and not c.startswith(LABEL_PREFIXES) and _numeric(t)]
    if not out:
        raise ValueError("no numeric feature columns found")
    return out


def is_text(arrow_type: str) -> bool:
    return arrow_type.lower() in ("string", "large_string", "string_view", "utf8")


def _numeric(arrow_type: str) -> bool:
    t = arrow_type.lower()
    return t.startswith(("int", "uint", "float", "double", "halffloat", "decimal")) or t == "bool"
