"""Numerai Classic medallion (ADR-0023, ADR-0119): tournament data from Numerai → Bronze → Silver → Gold features.

Tables (Iceberg, catalog-managed by Polaris):

* ``brz_numerai.tournament_raw``         rows as delivered + ingestion metadata (append-only)
* ``slv_numerai.tournament_clean``       validated rows, one per (id, era); watermark in properties
* ``slv_numerai.tournament_rejects``     quarantined rows with the rejection reason (dead-letter table)
* ``gld_numerai.fct_tournament_features`` per-era rank features in [0, 1] + data_type + label (rebuilt from Silver)

``id`` is Numerai's ticker of the stock and ``era`` is the date, such as 2026-01-30. The data belongs to Numerai and its
terms do not allow passing it on, so each installation downloads its own and nothing of it is in this repository.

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
from openlakehouse.config import get_settings
from openlakehouse.lakehouse.tables import conform, ensure_namespace, ensure_table, set_properties
from openlakehouse.pipelines.base import DataQualityError, Param, Pipeline, Refresh, Step, StepContext, StepOutcome
from openlakehouse.quality import validate
from pyiceberg.expressions import And, EqualTo, GreaterThanOrEqual, In, LessThanOrEqual
from pyiceberg.schema import Schema
from pyiceberg.types import DoubleType, IcebergType, NestedField, StringType, TimestamptzType

from .rules import gold_contract, silver_contract
from .source import Tournament
from .transforms import classify_sql, features_sql, silver_sql

BRONZE = "brz_numerai.tournament_raw"
SILVER = "slv_numerai.tournament_clean"
REJECTS = "slv_numerai.tournament_rejects"
FEATURES = "gld_numerai.fct_tournament_features"
SOURCE = "https://api-tournament.numer.ai"
GENERATED = "synthetic://numerai/classic-tournament"  # what versions before 1.19 made up
CREDIT = "Source: Numerai. Its terms do not allow passing the data on"
WATERMARK = "olh.watermark.bronze_ingested_at"
LOADED_SET = "olh.numerai.feature_set"
MAX_DATES = 1000
MAX_VALUES = 60_000_000  # rows times features of one run, about half a gigabyte
NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,47}$")
VERSION_RE = re.compile(r"^v\d+\.\d+$")
_KEYS = [("id", StringType(), True), ("era", StringType(), True), ("data_type", StringType(), True)]
_META = [("_batch_id", StringType(), False), ("_ingested_at", TimestamptzType(), False)]
_DOCS = {
    "id": "Numerai's ticker of the stock",
    "era": "Date, such as 2026-01-30",
    "data_type": "Which file of the tournament: train, validation or live",
    "target": "What to predict, from 0 to 1. Empty while it is not known yet. Never a feature",
}


def _schema(fields: list[tuple[str, IcebergType, bool]], identifier: tuple[str, ...] = ()) -> Schema:
    nested = [NestedField(i, n, t, required=req, doc=_DOCS.get(n)) for i, (n, t, req) in enumerate(fields, start=1)]
    return Schema(*nested, identifier_field_ids=[f.field_id for f in nested if f.name in identifier])


def _features(names: list[str]) -> list[tuple[str, IcebergType, bool]]:
    return [(f, DoubleType(), False) for f in names]


def bronze_schema(names: list[str]) -> Schema:
    keys = [(n, t, False) for n, t, _ in _KEYS]
    return _schema(
        [*keys, *_features(names), ("target", DoubleType(), False), ("_source", StringType(), False), *_META]
    )


def rejects_schema(names: list[str]) -> Schema:
    base = [(f.name, f.field_type, False) for f in bronze_schema(names).fields]
    return _schema([*base, ("_reject_reason", StringType(), False)])


def silver_schema(names: list[str]) -> Schema:
    return _schema([*_KEYS, *_features(names), ("target", DoubleType(), False), *_META], identifier=("id", "era"))


def gold_schema(names: list[str]) -> Schema:
    return _schema([*_KEYS, *_features(names), ("target", DoubleType(), False)], identifier=("id", "era"))


def _old_columns(ctx: StepContext, ident: str) -> list[str]:
    """Versions before 1.19 named their made-up features feature_001 and so on. Numerai's names are words."""
    if not ctx.catalog.table_exists(ident):
        return []
    names = [f.name for f in ctx.catalog.load_table(ident).schema().fields]
    return [n for n in names if re.fullmatch(r"feature_\d{3,4}", n)]


def _drop(ctx: StepContext, ident: str, columns: list[str]) -> None:
    with ctx.catalog.load_table(ident).update_schema() as change:
        for c in columns:
            change.delete_column(c)


def remove_generated(ctx: StepContext) -> int:
    """Delete the rows and columns that versions before 1.19 made up. Bronze says where each row is from. Silver does
    not, so there it is the era, which was a number of four digits. Earlier versions of the tables stay as usual."""
    removed = 0
    for ident in (BRONZE, REJECTS, SILVER):
        if not (old := _old_columns(ctx, ident)):
            continue
        tbl = ctx.catalog.load_table(ident)
        if ident == SILVER:
            eras = ctx.sql(f"SELECT DISTINCT era FROM lakehouse.{SILVER} WHERE regexp_full_match(era, '[0-9]{{4}}')")
            made_up = In("era", eras["era"].to_pylist()) if eras.num_rows else None
        else:
            made_up = EqualTo("_source", GENERATED)
        before = ctx.sql(f"SELECT count(*) AS n FROM lakehouse.{ident}")["n"][0].as_py()
        if before and made_up is not None:
            tbl.delete(made_up)
        left = ctx.sql(f"SELECT count(*) AS n FROM lakehouse.{ident}")["n"][0].as_py()
        removed += before - left
        if left == 0:
            _drop(ctx, ident, old)
    if removed:
        ctx.log(
            f"Removed {removed} generated rows of an earlier version. Earlier table versions still have them", "WARN"
        )
    return removed


def _names(ctx: StepContext) -> list[str]:
    """The features of the newest load, which the first step wrote down."""
    names = ctx.catalog.load_table(BRONZE).properties.get("olh.numerai.features", "")
    return names.split(",") if names else []


def _known(ctx: StepContext, feature_set: str) -> set[str]:
    """Dates that need no second download: loaded with these features, and with a target, which does not change."""
    if not ctx.catalog.table_exists(SILVER):
        return set()
    if ctx.catalog.load_table(SILVER).properties.get(LOADED_SET) != feature_set:
        return set()
    done = ctx.sql(f"SELECT era FROM lakehouse.{SILVER} GROUP BY era HAVING count(target) > 0")
    return set(done["era"].to_pylist())


# ---------------------------------------------------------------------------------------------- steps
def ingest_bronze(ctx: StepContext) -> StepOutcome:
    p, version = ctx.params, ctx.params["version"]
    feature_set, n_dates = p["feature_set"], int(p["dates"])
    batches: list[pa.Table] = []
    megabytes = 0.0
    with Tournament(get_settings().numerai_url, version) as numerai:
        features = numerai.feature_set(feature_set)
        known = _known(ctx, f"{version}/{feature_set}")
        names: list[str] = []
        left = n_dates
        for file in ("live.parquet", "validation.parquet", "train.parquet"):
            if left <= 0:
                break
            part = numerai.open(file)
            names = names or part.numeric(features)
            # The newest dates first. Live dates come on top of the wanted number.
            newest = part.dates()[-left:]
            wanted = set(newest) - known
            if part.data_type != "live":
                left -= len(newest)
            size = 0
            for rows in part.rows(names, wanted):
                batches.append(rows)
                size += rows.num_rows
                if sum(b.num_rows for b in batches) * len(names) > MAX_VALUES:
                    raise ValueError("That is too much for one run. Choose fewer dates or a smaller feature set")
            megabytes += part.remote.loaded / 1e6
            ctx.log(f"{file}: {size} rows of {len(wanted)} dates ({len(newest) - len(wanted)} dates are known)")
    if skipped := sorted(set(features) - set(names)):
        ctx.log(f"Left out, because they are not numbers: {', '.join(skipped)}")
    n = sum(b.num_rows for b in batches)
    ctx.log(f"Read {megabytes:.0f} MB from Numerai")
    if not ctx.quality(BRONZE, "the source has rows", n > 0 or bool(known), n, "> 0"):
        raise DataQualityError(f"Numerai {version} has no rows")

    remove_generated(ctx)
    ensure_namespace(ctx.catalog, "brz_numerai", {"comment": f"Bronze: tournament data as delivered. {CREDIT}"})
    tbl = ensure_table(
        ctx.catalog, BRONZE, bronze_schema(names), properties={"comment": f"Rows as delivered. {CREDIT}"}
    )
    set_properties(tbl, **{"olh.numerai.features": ",".join(names), LOADED_SET: f"{version}/{feature_set}"})
    if n:
        now = dt.datetime.now(dt.UTC)
        raw = pa.concat_tables(batches)
        data = (
            raw.append_column("_source", pa.array([SOURCE] * n))
            .append_column("_batch_id", pa.array([ctx.run_id] * n))
            .append_column("_ingested_at", pa.array([now] * n, pa.timestamp("us", tz="UTC")))
        )
        tbl = ctx.catalog.load_table(BRONZE)
        tbl.append(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SOURCE], [BRONZE])
    return StepOutcome(rows_in=n, rows_out=n, message=f"{len(names)} features")


def refine_silver(ctx: StepContext) -> StepOutcome:
    names = _names(ctx)
    ensure_namespace(ctx.catalog, "slv_numerai", {"comment": f"Silver: validated tournament rows. {CREDIT}"})
    silver = ensure_table(
        ctx.catalog, SILVER, silver_schema(names), properties={"comment": f"Validated tournament rows. {CREDIT}"}
    )
    rejects = ensure_table(ctx.catalog, REJECTS, rejects_schema(names), properties={"comment": "Quarantined rows"})
    wm = silver.properties.get(WATERMARK)
    where = f"WHERE _ingested_at > TIMESTAMPTZ '{wm}'" if wm else ""
    batch = ctx.sql(f"SELECT * FROM lakehouse.{BRONZE} {where}")
    ctx.log(f"Incremental read from Bronze: {batch.num_rows} new rows (watermark={wm})")
    if batch.num_rows == 0:
        return StepOutcome(rows_in=0, rows_out=0, message="no new bronze rows")

    con = duckdb.connect()
    con.register("batch", batch)
    con.execute(f"CREATE TABLE classified AS {classify_sql(names)}")
    bad = con.sql("SELECT * FROM classified WHERE _reject_reason IS NOT NULL").to_arrow_table()
    good = con.sql(silver_sql(names)).to_arrow_table()
    dup_count = batch.num_rows - bad.num_rows - good.num_rows
    reject_rate = bad.num_rows / batch.num_rows
    if not ctx.quality(SILVER, "reject rate below 5%", reject_rate < 0.05, f"{reject_rate:.3%}", "< 5%"):
        raise DataQualityError(f"{bad.num_rows} of {batch.num_rows} rows broke a rule, so the source may have changed")
    ctx.quality(SILVER, "duplicate deliveries removed", True, dup_count, ">= 0")
    validate(ctx, SILVER, silver_contract(names), good)

    if bad.num_rows:
        rejects.append(conform(bad, rejects), snapshot_properties={"olh.run_id": ctx.run_id})
        ctx.log(f"Quarantined {bad.num_rows} rows into {REJECTS}", "WARN")
    # Replace the loaded rows and keep the others of the same dates, in one commit.
    first, last = pc.min(good["era"]).as_py(), pc.max(good["era"]).as_py()
    con.register("good", good)
    con.register("before", ctx.sql(f"SELECT * FROM lakehouse.{SILVER} WHERE era BETWEEN '{first}' AND '{last}'"))
    kept = con.sql("SELECT * FROM before ANTI JOIN good USING (id, era)").to_arrow_table()
    updated = con.execute("SELECT count(*) FROM before SEMI JOIN good USING (id, era)").fetchall()[0][0]
    silver.overwrite(
        pa.concat_tables([conform(good, silver), conform(kept, silver)]),
        overwrite_filter=And(GreaterThanOrEqual("era", first), LessThanOrEqual("era", last)),
        snapshot_properties={"olh.run_id": ctx.run_id},
    )
    # Last: a run that fails before this reads the same Bronze rows again.
    loaded = ctx.catalog.load_table(BRONZE).properties[LOADED_SET]
    new_wm = pc.max(batch["_ingested_at"]).as_py().isoformat()
    set_properties(ctx.catalog.load_table(SILVER), **{WATERMARK: new_wm, LOADED_SET: loaded})
    ctx.lineage([BRONZE], [SILVER, REJECTS])
    return StepOutcome(
        rows_in=batch.num_rows,
        rows_out=good.num_rows,
        snapshot_id=ctx.catalog.load_table(SILVER).current_snapshot().snapshot_id,
        message=f"{bad.num_rows} rejected, {dup_count} duplicates dropped, "
        f"{good.num_rows - updated} inserted, {updated} updated",
    )


def build_features(ctx: StepContext) -> StepOutcome:
    names = _names(ctx)
    ensure_namespace(ctx.catalog, "gld_numerai", {"comment": f"Gold: features for training and scoring. {CREDIT}"})
    silver_rows = ctx.sql(f"SELECT * FROM lakehouse.{SILVER}")
    con = duckdb.connect()
    con.register("silver", silver_rows)
    features = con.sql(features_sql(names)).to_arrow_table()
    if not ctx.quality(
        FEATURES,
        "one feature row per silver row",
        features.num_rows == silver_rows.num_rows > 0,
        features.num_rows,
        silver_rows.num_rows,
    ):
        raise DataQualityError("feature row count mismatch")
    validate(ctx, FEATURES, gold_contract(names), features)
    # Write only after every Gold check passed, so a failed run leaves Gold untouched.
    if old := _old_columns(ctx, FEATURES):
        _drop(ctx, FEATURES, old)
    tbl = ensure_table(
        ctx.catalog,
        FEATURES,
        gold_schema(names),
        properties={"comment": f"Per-era rank features in [0, 1]; target is the label, never a feature. {CREDIT}"},
    )
    tbl.overwrite(conform(features, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    tbl = ctx.catalog.load_table(FEATURES)
    ctx.lineage([SILVER], [FEATURES])
    return StepOutcome(
        rows_in=silver_rows.num_rows, rows_out=features.num_rows, snapshot_id=tbl.current_snapshot().snapshot_id
    )


# ----------------------------------------------------------------------------------------- definition
def validate_medallion(p: dict) -> None:
    if not 1 <= int(p["dates"]) <= MAX_DATES:
        raise ValueError(f"dates must be between 1 and {MAX_DATES}")
    if not VERSION_RE.fullmatch(p["version"] or ""):
        raise ValueError("version must look like v6.0")
    if not NAME_RE.fullmatch(p["feature_set"] or ""):
        raise ValueError("feature_set must be a name such as small")


medallion = Pipeline(
    name="numerai_medallion",
    title="Numerai Classic: raw → clean → features",
    description="Downloads the newest dates of Numerai's tournament data into this installation, validates and "
    "quarantines them into Silver, and builds per-era rank features and the label in Gold. Numerai's terms "
    "(https://numer.ai/terms) apply to you: do not pass the data on. Train and score with train_tabular and "
    "batch_inference on gld_numerai.fct_tournament_features. Nothing is submitted.",
    domain="numerai",
    example="How many stocks does each of the newest dates of the Numerai data have?",
    refresh=Refresh("0 15 * * 6"),
    topics=("numerai", "tournament data"),
    terms="https://numer.ai/terms",
    params=[
        Param("dates", "integer", 52, "How many of the newest dates to load, next to the live one"),
        Param("feature_set", "string", "small", "Which of Numerai's feature sets: small, medium or all"),
        Param("version", "string", "v6.0", "Version of Numerai's data"),
    ],
    retired_params=("n_stocks", "n_eras", "n_live_eras", "n_features", "seed", "inject_errors"),
    validate=validate_medallion,
    steps=[
        Step(
            "ingest_bronze",
            "Download the newest dates from Numerai and append them to Bronze",
            ingest_bronze,
            inputs=[SOURCE],
            outputs=[BRONZE],
        ),
        Step(
            "refine_silver",
            "Validate, quarantine, de-duplicate and put into Silver",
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
