"""SQL transforms of the Numerai medallion (DuckDB over Arrow batches; ADR-0023, ADR-0119).

Kept free of catalog access so the classification, de-duplication and rank rules are unit-tested directly.
"""

from __future__ import annotations


def _q(name: str) -> str:
    if '"' in name:
        raise ValueError(f"invalid column name {name!r}")
    return f'"{name}"'


def classify_sql(names: list[str], source: str = "batch") -> str:
    """Adds ``_reject_reason`` (NULL when the row is clean). The first failing rule wins. A feature may be missing:
    Numerai says that some are. The target of recent dates is not known yet."""
    broken = " OR ".join(f"NOT isfinite({_q(f)})" for f in names)
    empty = " AND ".join(f"{_q(f)} IS NULL" for f in names)
    return f"""
    SELECT *, CASE
        WHEN id IS NULL OR trim(id) = '' THEN 'missing id'
        WHEN try_cast(era AS DATE) IS NULL THEN 'invalid era'
        WHEN data_type IS NULL OR data_type NOT IN ('train', 'validation', 'live') THEN 'unknown data_type'
        WHEN {broken} THEN 'feature is not a number'
        WHEN {empty} THEN 'no features'
        WHEN target IS NOT NULL AND NOT (target BETWEEN 0 AND 1) THEN 'target outside [0, 1]'
        WHEN data_type = 'train' AND target IS NULL THEN 'missing target on a training row'
        WHEN data_type = 'live' AND target IS NOT NULL THEN 'target on a live row'
        ELSE NULL END AS _reject_reason
    FROM {source}"""


def silver_sql(names: list[str], source: str = "classified") -> str:
    """Clean rows only, one per (id, era): the latest ingested copy of a re-delivered row wins. A date is first live and
    later part of the validation file, so in one delivery the copy that is not live wins."""
    cols = ", ".join(_q(f) for f in names)
    return f"""
    SELECT id, era, data_type, {cols}, target, _batch_id, _ingested_at
    FROM (
        SELECT trim(id) AS id, era, data_type, {cols}, target, _batch_id, _ingested_at,
               row_number() OVER (
                   PARTITION BY trim(id), era ORDER BY _ingested_at DESC, data_type = 'live', target NULLS LAST
               ) AS rn
        FROM {source}
        WHERE _reject_reason IS NULL
    )
    WHERE rn = 1"""


def features_sql(names: list[str], source: str = "silver") -> str:
    """Per-era percentile ranks of every feature in [0, 1] (Numerai-style rank features). Each era is ranked
    only against itself, so a row's features never depend on other eras (no look-ahead). A missing value stays missing
    and does not change the ranks of the others."""
    ranks = ",\n           ".join(
        f"CASE WHEN {c} IS NOT NULL THEN percent_rank() OVER (PARTITION BY era, {c} IS NULL ORDER BY {c}) END AS {c}"
        for c in map(_q, names)
    )
    return f"""
    SELECT id, era, data_type,
           {ranks},
           target
    FROM {source}"""
