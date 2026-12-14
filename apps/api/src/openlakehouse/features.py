"""Feature views (ADR-0033): named, reusable features of one Iceberg table.

A feature view says which columns of a table are features, which column identifies the entity (a symbol, a
customer) and which column says *when* a row's values became true (the event time). ``availability_lag_s`` is how
long after the event time the values can actually be used (data published the next morning: one day), and
``ttl_s`` how long they stay valid. The ``build_training_set`` pipeline joins any number of views onto a label
table point-in-time correctly, so a model never sees a value from the future of its label.

This module holds what both the API and the pipeline need: the checks of a definition against a table schema,
the JSON spec of a view and the lookup of views by name.
"""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import FeatureView

VIEW_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,47}$")
TABLE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}\.[A-Za-z_][A-Za-z0-9_]{0,127}$")
COLUMN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
LABEL_PREFIXES = ("target_", "label_", "y_")
MAX_FEATURES = 200
MAX_LAG_S = 366 * 86400
SEPARATOR = "__"  # training-set columns are <view>__<feature>


def is_numeric(arrow_type: str) -> bool:
    t = arrow_type.lower()
    return t.startswith(("int", "uint", "float", "double", "halffloat", "decimal")) or t in ("bool", "boolean")


def is_temporal(arrow_type: str) -> bool:
    return arrow_type.lower().startswith(("date", "timestamp"))


def is_label_like(column: str) -> bool:
    return column.startswith(LABEL_PREFIXES)


def check_definition(
    *,
    name: str,
    source_table: str,
    entity_column: str,
    time_column: str,
    features: list[str],
    availability_lag_s: int,
    ttl_s: int | None,
    columns: dict[str, str] | None,
) -> None:
    """Raise ``ValueError`` with a user-facing message when a definition is not usable.

    ``columns`` is the source table's ``{column: type}`` map; ``None`` skips the schema checks."""
    if not VIEW_NAME_RE.fullmatch(name or ""):
        raise ValueError("name must match ^[a-z][a-z0-9_]{0,47}$")
    if SEPARATOR in name:
        raise ValueError(f"name cannot contain {SEPARATOR!r} (it separates view and feature in training sets)")
    if not TABLE_RE.fullmatch(source_table or ""):
        raise ValueError("source_table must be <namespace>.<table>")
    for what, col in (("entity_column", entity_column), ("time_column", time_column)):
        if not COLUMN_RE.fullmatch(col or ""):
            raise ValueError(f"{what} must be a column name")
    if entity_column == time_column:
        raise ValueError("entity_column and time_column must differ")
    if not features:
        raise ValueError("a feature view needs at least one feature column")
    if len(features) > MAX_FEATURES:
        raise ValueError(f"at most {MAX_FEATURES} features per view")
    if len(set(features)) != len(features):
        raise ValueError("feature columns are listed twice")
    for f in features:
        if not COLUMN_RE.fullmatch(f):
            raise ValueError(f"invalid feature column name {f!r}")
    bad = [f for f in features if f in (entity_column, time_column) or is_label_like(f)]
    if bad:
        raise ValueError(f"columns cannot be features (entity, time or label-like target_/label_/y_): {bad}")
    if not 0 <= int(availability_lag_s) <= MAX_LAG_S:
        raise ValueError("availability_lag_s must be between 0 and 366 days")
    if ttl_s is not None and not 0 < int(ttl_s) <= 10 * MAX_LAG_S:
        raise ValueError("ttl_s must be positive (and at most ten years)")
    if columns is None:
        return
    missing = [c for c in (entity_column, time_column, *features) if c not in columns]
    if missing:
        raise ValueError(f"{source_table} has no columns {missing}")
    if not is_temporal(columns[time_column]):
        raise ValueError(f"time_column {time_column} must be a date or timestamp (it is {columns[time_column]})")
    non_numeric = [f for f in features if not is_numeric(columns[f])]
    if non_numeric:
        raise ValueError(f"feature columns must be numeric: {non_numeric}")


def spec(v: FeatureView) -> dict[str, Any]:
    """The definition a training set records (and the pipeline uses)."""
    return {
        "name": v.name,
        "source_table": v.source_table,
        "entity_column": v.entity_column,
        "time_column": v.time_column,
        "features": list(v.features or []),
        "availability_lag_s": int(v.availability_lag_s or 0),
        "ttl_s": None if v.ttl_s is None else int(v.ttl_s),
    }


def parse_names(raw: str | list[str] | None) -> list[str]:
    names = raw if isinstance(raw, list) else [n.strip() for n in (raw or "").split(",")]
    names = [n for n in names if n]
    for n in names:
        if not VIEW_NAME_RE.fullmatch(n):
            raise ValueError(f"invalid feature view name {n!r}")
    if len(set(names)) != len(names):
        raise ValueError("a feature view is listed twice")
    return names


def load_views(db: Session, names: list[str]) -> list[dict[str, Any]]:
    """Specs of the named views, in the given order; unknown names raise ``ValueError``."""
    rows = {v.name: v for v in db.scalars(select(FeatureView).where(FeatureView.name.in_(names)))}
    unknown = [n for n in names if n not in rows]
    if unknown:
        raise ValueError(f"unknown feature views: {unknown}")
    return [spec(rows[n]) for n in names]
