"""Pandera data contracts for the Numerai tables (ADR-0011, ADR-0023).

Silver rows must already satisfy the contract after quarantine and de-duplication, and Gold rows after the
rank transform, so a failure there is a pipeline bug rather than bad source data. Both are blocking.
"""

from __future__ import annotations

from openlakehouse.quality import pa

from .synthetic import DATA_TYPES

ERA_PATTERN = r"^[0-9]{4}$"
ID_PATTERN = r"^[A-Za-z0-9_.\-]{1,64}$"


def _columns(names: list[str], feature_nullable: bool) -> dict:
    cols = {
        "id": pa.Column(str, [pa.Check.str_matches(ID_PATTERN)], nullable=False),
        "era": pa.Column(str, [pa.Check.str_matches(ERA_PATTERN)], nullable=False),
        "data_type": pa.Column(str, pa.Check.isin(list(DATA_TYPES)), nullable=False),
        "target": pa.Column(float, pa.Check.in_range(0, 1), nullable=True),
    }
    for f in names:
        cols[f] = pa.Column(float, pa.Check.in_range(0, 1), nullable=feature_nullable)
    return cols


def silver_contract(names: list[str]) -> pa.DataFrameSchema:
    """Clean tournament rows: features in [0, 1], label in [0, 1] only on labelled eras, one row per (id, era)."""
    return pa.DataFrameSchema(
        _columns(names, feature_nullable=False),
        unique=["id", "era"],
        checks=[
            pa.Check(lambda df: (df["data_type"] == "live") | df["target"].notna(), name="labelled rows have a target"),
            pa.Check(lambda df: (df["data_type"] != "live") | df["target"].isna(), name="live rows have no target"),
        ],
    )


def gold_contract(names: list[str]) -> pa.DataFrameSchema:
    """Feature table: every feature is a per-era rank in [0, 1]; one row per (id, era)."""
    return pa.DataFrameSchema(_columns(names, feature_nullable=False), unique=["id", "era"])
