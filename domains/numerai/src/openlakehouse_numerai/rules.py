"""Pandera data contracts for the Numerai tables (ADR-0011, ADR-0023).

Silver rows must already satisfy the contract after quarantine and de-duplication, and Gold rows after the
rank transform, so a failure there is a pipeline bug rather than bad source data. Both are blocking.
"""

from __future__ import annotations

from openlakehouse.quality import pa

DATA_TYPES = ("train", "validation", "live")
ERA_PATTERN = r"^\d{4}-\d{2}-\d{2}$"


def _columns(names: list[str], feature_check: pa.Check | None) -> dict:
    return {
        "id": pa.Column(str, pa.Check.str_length(1, 64), nullable=False),
        "era": pa.Column(str, [pa.Check.str_matches(ERA_PATTERN)], nullable=False),
        "data_type": pa.Column(str, pa.Check.isin(list(DATA_TYPES)), nullable=False),
        "target": pa.Column(float, pa.Check.in_range(0, 1), nullable=True),
        **{f: pa.Column(float, feature_check, nullable=True) for f in names},
    }


def silver_contract(names: list[str]) -> pa.DataFrameSchema:
    """Clean tournament rows: a label in [0, 1] or none, never one on a live row, and one row per (id, era)."""
    return pa.DataFrameSchema(
        _columns(names, None),
        unique=["id", "era"],
        checks=[
            pa.Check(
                lambda df: (df["data_type"] != "train") | df["target"].notna(), name="training rows have a target"
            ),
            pa.Check(lambda df: (df["data_type"] != "live") | df["target"].isna(), name="live rows have no target"),
        ],
    )


def gold_contract(names: list[str]) -> pa.DataFrameSchema:
    """Feature table: every feature is a per-era rank in [0, 1]; one row per (id, era)."""
    return pa.DataFrameSchema(_columns(names, pa.Check.in_range(0, 1)), unique=["id", "era"])
