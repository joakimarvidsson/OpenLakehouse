"""Numerai Classic medallion (ADR-0023): synthetic tournament rows → Bronze → Silver → Gold features.

Tables (Iceberg, catalog-managed by Polaris):

* ``brz_numerai.tournament_raw``         rows exactly as delivered + ingestion metadata (append-only)
* ``slv_numerai.tournament_clean``       validated rows, one per (id, era), upserted; watermark in properties
* ``slv_numerai.tournament_rejects``     quarantined rows with the rejection reason (dead-letter table)
* ``gld_numerai.fct_tournament_features`` per-era rank features in [0, 1] + data_type + label (rebuilt from Silver)

Predictions are not produced here. Training and batch scoring reuse the M4 ML pipelines (``train_tabular`` with
``feature_table=gld_numerai.fct_tournament_features``, ``target``, ``time_column=era``, ``entity_column=id``;
``batch_inference`` appends to ``gld_ml.predictions_<model>``). Submitting predictions is the separate
``numerai_submit`` pipeline, which is refused (see :mod:`openlakehouse_numerai.submission`).
"""

from __future__ import annotations

import datetime as dt
import re

import duckdb
import pyarrow as pa
import pyarrow.compute as pc
from openlakehouse.lakehouse.tables import conform, ensure_namespace, ensure_table, set_properties
from openlakehouse.pipelines.base import DataQualityError, Param, Pipeline, Step, StepContext, StepOutcome
from openlakehouse.quality import validate
from pyiceberg.schema import Schema
from pyiceberg.types import DoubleType, IcebergType, NestedField, StringType, TimestamptzType

from . import synthetic
from .rules import gold_contract, silver_contract
from .transforms import classify_sql, features_sql, silver_sql

BRONZE = "brz_numerai.tournament_raw"
SILVER = "slv_numerai.tournament_clean"
REJECTS = "slv_numerai.tournament_rejects"
FEATURES = "gld_numerai.fct_tournament_features"
SOURCE = "synthetic://numerai/classic-tournament"
WATERMARK = "olh.watermark.bronze_ingested_at"
MAX_ROWS = 2_000_000
NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,47}$")


def _ice(t: pa.DataType) -> IcebergType:
    if pa.types.is_string(t):
        return StringType()
    if pa.types.is_float64(t):
        return DoubleType()
    raise ValueError(f"unsupported column type {t}")


def _schema(fields: list[tuple[str, IcebergType, bool]], identifier: tuple[str, ...] = ()) -> Schema:
    nested = [NestedField(i, n, t, required=req) for i, (n, t, req) in enumerate(fields, start=1)]
    return Schema(*nested, identifier_field_ids=[f.field_id for f in nested if f.name in identifier])


def bronze_schema(n_features: int) -> Schema:
    fields = [(n, _ice(t), False) for n, t in synthetic.raw_fields(n_features)]
    fields += [
        ("_source", StringType(), False),
        ("_batch_id", StringType(), False),
        ("_ingested_at", TimestamptzType(), False),
    ]
    return _schema(fields)


def silver_schema(n_features: int) -> Schema:
    feats = [(f, DoubleType(), True) for f in synthetic.feature_names(n_features)]
    return _schema(
        [
            ("id", StringType(), True),
            ("era", StringType(), True),
            ("data_type", StringType(), True),
            *feats,
            ("target", DoubleType(), False),
            ("_batch_id", StringType(), False),
            ("_ingested_at", TimestamptzType(), False),
        ],
        identifier=("id", "era"),
    )


def rejects_schema(n_features: int) -> Schema:
    base = [(f.name, f.field_type, False) for f in bronze_schema(n_features).fields]
    return _schema([*base, ("_reject_reason", StringType(), False)])


def gold_schema(n_features: int) -> Schema:
    feats = [(f, DoubleType(), True) for f in synthetic.feature_names(n_features)]
    return _schema(
        [
            ("id", StringType(), True),
            ("era", StringType(), True),
            ("data_type", StringType(), True),
            *feats,
            ("target", DoubleType(), False),
        ],
        identifier=("id", "era"),
    )


def _names(p: dict) -> list[str]:
    return synthetic.feature_names(int(p["n_features"]))


# ---------------------------------------------------------------------------------------------- steps
def ingest_bronze(ctx: StepContext) -> StepOutcome:
    p = ctx.params
    n_features = int(p["n_features"])
    raw = synthetic.generate(
        n_stocks=int(p["n_stocks"]),
        n_eras=int(p["n_eras"]),
        n_live_eras=int(p["n_live_eras"]),
        n_features=n_features,
        seed=int(p["seed"]),
        corrupt=bool(p["inject_errors"]),
    )
    ctx.log(
        f"Generated {raw.num_rows} synthetic tournament rows ({p['n_stocks']} stocks x {p['n_eras']} eras, "
        f"{n_features} features)"
    )
    if not ctx.quality(BRONZE, "batch is non-empty", raw.num_rows > 0, raw.num_rows, "> 0"):
        raise DataQualityError("empty source batch")

    ensure_namespace(ctx.catalog, "brz_numerai", {"comment": "Bronze: raw Numerai-shaped tournament data"})
    tbl = ensure_table(ctx.catalog, BRONZE, bronze_schema(n_features), properties={"comment": "Raw rows as delivered"})
    drift = sorted(set(raw.column_names) - {f.name for f in tbl.schema().fields})
    ctx.quality(
        BRONZE, "no unexpected source columns (schema drift)", not drift, drift or "none", "none", warn_only=True
    )
    now = dt.datetime.now(dt.UTC)
    data = (
        raw.append_column("_source", pa.array([SOURCE] * raw.num_rows))
        .append_column("_batch_id", pa.array([ctx.run_id] * raw.num_rows))
        .append_column("_ingested_at", pa.array([now] * raw.num_rows, pa.timestamp("us", tz="UTC")))
    )
    tbl.append(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    tbl = ctx.catalog.load_table(BRONZE)
    ctx.lineage([SOURCE], [BRONZE])
    return StepOutcome(rows_in=raw.num_rows, rows_out=raw.num_rows, snapshot_id=tbl.current_snapshot().snapshot_id)


def refine_silver(ctx: StepContext) -> StepOutcome:
    p = ctx.params
    names = _names(p)
    n = len(names)
    ensure_namespace(ctx.catalog, "slv_numerai", {"comment": "Silver: validated Numerai tournament rows"})
    silver = ensure_table(
        ctx.catalog,
        SILVER,
        silver_schema(n),
        properties={"comment": "Validated tournament rows", "write.upsert.enabled": "true"},
    )
    rejects = ensure_table(ctx.catalog, REJECTS, rejects_schema(n), properties={"comment": "Quarantined rows"})
    wm = silver.properties.get(WATERMARK)
    where = f"WHERE _ingested_at > TIMESTAMPTZ '{wm}'" if wm else ""
    batch = ctx.sql(f"SELECT * FROM lakehouse.{BRONZE} {where}")
    ctx.log(f"Incremental read from Bronze: {batch.num_rows} new rows (watermark={wm})")
    if batch.num_rows == 0:
        return StepOutcome(rows_in=0, rows_out=0, message="no new bronze rows")

    con = duckdb.connect()
    con.register("batch", batch)
    classified = con.execute(classify_sql(names)).to_arrow_table()
    con.register("classified", classified)
    bad = classified.filter(pc.is_valid(classified["_reject_reason"]))
    good = con.execute(silver_sql(names)).to_arrow_table()
    dup_count = classified.num_rows - bad.num_rows - good.num_rows
    reject_rate = bad.num_rows / classified.num_rows
    ctx.quality(SILVER, "reject rate below 5%", reject_rate < 0.05, f"{reject_rate:.3%}", "< 5%")
    ctx.quality(SILVER, "duplicate deliveries removed", True, dup_count, ">= 0")
    keys = con.execute("SELECT count(*) - count(DISTINCT (id, era)) FROM good").fetchone()[0]
    if not ctx.quality(SILVER, "unique (id, era)", keys == 0, keys, 0):
        raise DataQualityError("duplicate keys after de-duplication")
    validate(ctx, SILVER, silver_contract(names), good)

    if bad.num_rows:
        rejects.append(conform(bad, rejects), snapshot_properties={"olh.run_id": ctx.run_id})
        ctx.log(f"Quarantined {bad.num_rows} rows into {REJECTS}", "WARN")
    res = silver.upsert(conform(good, silver), join_cols=["id", "era"])
    ctx.log(f"Silver upsert: {res.rows_inserted} inserted, {res.rows_updated} updated")
    new_wm = pc.max(batch["_ingested_at"]).as_py()
    set_properties(ctx.catalog.load_table(SILVER), **{WATERMARK: new_wm.isoformat()})
    silver = ctx.catalog.load_table(SILVER)
    ctx.lineage([BRONZE], [SILVER, REJECTS])
    return StepOutcome(
        rows_in=batch.num_rows,
        rows_out=good.num_rows,
        snapshot_id=silver.current_snapshot().snapshot_id,
        message=f"{bad.num_rows} rejected, {dup_count} duplicates dropped, "
        f"{res.rows_inserted} inserted, {res.rows_updated} updated",
    )


def build_features(ctx: StepContext) -> StepOutcome:
    names = _names(ctx.params)
    ensure_namespace(ctx.catalog, "gld_numerai", {"comment": "Gold: Numerai feature tables for training and scoring"})
    silver_rows = ctx.sql(f"SELECT * FROM lakehouse.{SILVER}")
    con = duckdb.connect()
    con.register("silver", silver_rows)
    features = con.execute(features_sql(names)).to_arrow_table()
    if not ctx.quality(
        FEATURES,
        "one feature row per silver row",
        features.num_rows == silver_rows.num_rows,
        features.num_rows,
        silver_rows.num_rows,
    ):
        raise DataQualityError("feature row count mismatch")
    validate(ctx, FEATURES, gold_contract(names), features)
    # Write only after every Gold check passed, so a failed run leaves Gold untouched.
    tbl = ensure_table(
        ctx.catalog,
        FEATURES,
        gold_schema(len(names)),
        properties={"comment": "Per-era rank features in [0, 1]; target is the label, never a feature"},
    )
    tbl.overwrite(conform(features, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    tbl = ctx.catalog.load_table(FEATURES)
    ctx.lineage([SILVER], [FEATURES])
    return StepOutcome(
        rows_in=silver_rows.num_rows, rows_out=features.num_rows, snapshot_id=tbl.current_snapshot().snapshot_id
    )


# ----------------------------------------------------------------------------------------- definition
def validate_medallion(p: dict) -> None:
    n_stocks, n_eras, n_live = int(p["n_stocks"]), int(p["n_eras"]), int(p["n_live_eras"])
    if not 2 <= n_stocks <= 5000:
        raise ValueError("n_stocks must be between 2 and 5000")
    if not 2 <= n_eras <= 2000:
        raise ValueError("n_eras must be between 2 and 2000")
    if not 0 <= n_live <= n_eras - 2:
        raise ValueError("n_live_eras must leave at least two labelled eras")
    if not 1 <= int(p["n_features"]) <= synthetic.MAX_FEATURES:
        raise ValueError(f"n_features must be between 1 and {synthetic.MAX_FEATURES}")
    if n_stocks * n_eras > MAX_ROWS:
        raise ValueError(f"at most {MAX_ROWS} synthetic rows per run")


medallion = Pipeline(
    name="numerai_medallion",
    title="Numerai Classic: raw → clean → features",
    description="Generates synthetic Numerai-shaped tournament rows (never real Numerai data), validates and "
    "quarantines them into Silver, and builds per-era rank features and the label in Gold. Train and score with "
    "train_tabular and batch_inference on gld_numerai.fct_tournament_features.",
    domain="numerai",
    params=[
        Param("n_stocks", "integer", 60, "Synthetic stocks per era"),
        Param("n_eras", "integer", 60, "Synthetic weekly eras, including live eras"),
        Param("n_live_eras", "integer", 4, "Trailing eras without targets (live)"),
        Param("n_features", "integer", 20, "Synthetic feature_* columns (Numerai v4 has 310)"),
        Param("seed", "integer", 42, "Random seed (deterministic output)"),
        Param("inject_errors", "boolean", True, "Inject duplicate and invalid rows to exercise validation"),
    ],
    validate=validate_medallion,
    steps=[
        Step(
            "ingest_bronze",
            "Generate the synthetic batch and append it to Bronze",
            ingest_bronze,
            inputs=[SOURCE],
            outputs=[BRONZE],
        ),
        Step(
            "refine_silver",
            "Validate, quarantine, de-duplicate and upsert into Silver",
            refine_silver,
            inputs=[BRONZE],
            outputs=[SILVER, REJECTS],
        ),
        Step(
            "build_features",
            "Rank every feature within its era and rebuild the feature table",
            build_features,
            inputs=[SILVER],
            outputs=[FEATURES],
        ),
    ],
)
