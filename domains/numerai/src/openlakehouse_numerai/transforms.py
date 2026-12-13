"""SQL transforms of the Numerai medallion (DuckDB over Arrow batches; ADR-0023).

Kept free of catalog access so the classification, de-duplication and rank rules are unit-tested directly.
"""

from __future__ import annotations


def _q(name: str) -> str:
    if '"' in name:
        raise ValueError(f"invalid column name {name!r}")
    return f'"{name}"'


def classify_sql(names: list[str], source: str = "batch") -> str:
    """Adds ``_reject_reason`` (NULL when the row is clean). The first failing rule wins."""
    feature_bad = " OR ".join(f"({_q(f)} IS NULL OR {_q(f)} < 0 OR {_q(f)} > 1)" for f in names)
    return f"""
    SELECT *, CASE
        WHEN id IS NULL OR trim(id) = '' THEN 'missing id'
        WHEN era IS NULL OR NOT regexp_matches(era, '^[0-9]{{4}}$') THEN 'invalid era'
        WHEN data_type IS NULL OR data_type NOT IN ('train', 'validation', 'live') THEN 'unknown data_type'
        WHEN {feature_bad} THEN 'feature missing or outside [0, 1]'
        WHEN target IS NOT NULL AND (target < 0 OR target > 1) THEN 'target outside [0, 1]'
        WHEN data_type <> 'live' AND target IS NULL THEN 'missing target on a labelled row'
        WHEN data_type = 'live' AND target IS NOT NULL THEN 'target on a live row'
        ELSE NULL END AS _reject_reason
    FROM {source}"""


def silver_sql(names: list[str], source: str = "classified") -> str:
    """Clean rows only, one per (id, era): the latest ingested copy of a re-delivered row wins."""
    cols = ", ".join(_q(f) for f in names)
    return f"""
    SELECT id, era, data_type, {cols}, target, _batch_id, _ingested_at
    FROM (
        SELECT trim(id) AS id, era, data_type, {cols}, target, _batch_id, _ingested_at,
               row_number() OVER (PARTITION BY trim(id), era ORDER BY _ingested_at DESC) AS rn
        FROM {source}
        WHERE _reject_reason IS NULL
    )
    WHERE rn = 1"""


def features_sql(names: list[str], source: str = "silver") -> str:
    """Per-era percentile ranks of every feature in [0, 1] (Numerai-style rank features). Each era is ranked
    only against itself, so a row's features never depend on other eras (no look-ahead)."""
    ranks = ",\n           ".join(f"percent_rank() OVER (PARTITION BY era ORDER BY {_q(f)}) AS {_q(f)}" for f in names)
    return f"""
    SELECT id, era, data_type,
           {ranks},
           target
    FROM {source}"""
