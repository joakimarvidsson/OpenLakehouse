"""``build_training_set`` (ADR-0033): point-in-time join of feature views onto a label table.

The *spine* is a table of label rows: an entity column, a time column and one or more label columns
(``target_*``, ``label_*`` or ``y_*``, so no training pipeline can mistake them for inputs). For every spine row and
every requested feature view, the newest row of the same entity whose values were *available* at the spine time
(``event_time + availability_lag <= spine time``, and no older than the view's ``ttl``) is attached, through
:func:`openlakehouse_ml.features.point_in_time_join`. Columns are named ``<view>__<feature>``, plus
``<view>__as_of`` (the event time of the row used; null when none qualified).

The result replaces ``gld_ml.training_<name>`` (an Iceberg overwrite, so earlier builds stay reachable by time
travel). The table records the definition (spine, labels, view specs) in its properties and the snapshot ids it
read in the snapshot summary, so a training set can be rebuilt exactly. ``train_tabular`` takes it directly as
``feature_table`` (entity and time column as in the spine).
"""

from __future__ import annotations

import json
from typing import Any

import pandas as pd
import pyarrow as pa
from openlakehouse.db import session_scope
from openlakehouse.features import COLUMN_RE, SEPARATOR, TABLE_RE, VIEW_NAME_RE, is_label_like, load_views, parse_names
from openlakehouse.lakehouse.tables import DEFAULT_TABLE_PROPERTIES, conform, ensure_namespace, set_properties
from openlakehouse.pipelines.base import DataQualityError, Param, Pipeline, Step, StepContext, StepOutcome
from pyiceberg.exceptions import NoSuchTableError

from .features import point_in_time_join

NAMESPACE = "gld_ml"
PREFIX = "training_"
MAX_VIEWS = 20


def training_table(name: str) -> str:
    return f"{NAMESPACE}.{PREFIX}{name}"


def _labels(raw: str | None) -> list[str]:
    cols = [c.strip() for c in (raw or "").split(",") if c.strip()]
    if not cols:
        raise ValueError("labels: at least one label column is required")
    for c in cols:
        if not COLUMN_RE.fullmatch(c):
            raise ValueError(f"invalid label column name {c!r}")
        if not is_label_like(c):
            raise ValueError(f"label column {c!r} must start with target_, label_ or y_ (so it is never a feature)")
    if len(set(cols)) != len(cols):
        raise ValueError("a label column is listed twice")
    return cols


def validate(p: dict[str, Any]) -> None:
    if not VIEW_NAME_RE.fullmatch(p.get("name") or ""):
        raise ValueError("name must match ^[a-z][a-z0-9_]{0,47}$ (it names gld_ml.training_<name>)")
    if not TABLE_RE.fullmatch(p.get("spine_table") or ""):
        raise ValueError("spine_table must be <namespace>.<table>")
    for k in ("entity_column", "time_column"):
        if not COLUMN_RE.fullmatch(p.get(k) or ""):
            raise ValueError(f"{k} must be a column name")
    if p["entity_column"] == p["time_column"]:
        raise ValueError("entity_column and time_column must differ")
    labels = _labels(p.get("labels"))
    if {p["entity_column"], p["time_column"]} & set(labels):
        raise ValueError("a label cannot be the entity or time column")
    names = parse_names(p.get("feature_views"))
    if not names:
        raise ValueError("feature_views: at least one feature view is required")
    if len(names) > MAX_VIEWS:
        raise ValueError(f"at most {MAX_VIEWS} feature views per training set")
    if p.get("spine_snapshot_id") is not None and int(p["spine_snapshot_id"]) <= 0:
        raise ValueError("spine_snapshot_id must be a positive Iceberg snapshot id")
    with session_scope() as db:
        load_views(db, names)


def _read(ctx: StepContext, table: str, columns: list[str], snapshot_id: int | None = None) -> tuple[pa.Table, int]:
    try:
        tbl = ctx.catalog.load_table(table)
    except NoSuchTableError:
        raise ValueError(f"table {table} does not exist") from None
    snap = tbl.snapshot_by_id(int(snapshot_id)) if snapshot_id is not None else tbl.current_snapshot()
    if snap is None:
        raise ValueError(f"{table} has no data" if snapshot_id is None else f"{table} has no snapshot {snapshot_id}")
    names = {f.name for f in tbl.schemas()[snap.schema_id].fields} if snap.schema_id is not None else None
    missing = [c for c in columns if names is not None and c not in names]
    if missing:
        raise ValueError(f"{table} has no columns {missing}")
    return tbl.scan(snapshot_id=snap.snapshot_id, selected_fields=tuple(columns)).to_arrow(), snap.snapshot_id


def build(ctx: StepContext) -> StepOutcome:
    p = ctx.params
    name, spine_table = p["name"], p["spine_table"]
    ent, tcol, labels = p["entity_column"], p["time_column"], _labels(p["labels"])
    with session_scope() as db:
        views = load_views(db, parse_names(p["feature_views"]))

    spine_arrow, spine_snap = _read(ctx, spine_table, [ent, tcol, *labels], p.get("spine_snapshot_id"))
    if not ctx.quality(spine_table, "spine has rows", spine_arrow.num_rows > 0, spine_arrow.num_rows, "> 0"):
        raise DataQualityError("the spine table is empty")
    spine = spine_arrow.to_pandas().sort_values([tcol, ent], kind="mergesort").reset_index(drop=True)
    if spine[tcol].isna().any() or spine[ent].isna().any():
        raise DataQualityError(f"the spine has rows with a null {ent} or {tcol}")
    ctx.log(f"Spine {spine_table}@{spine_snap}: {len(spine)} rows, labels {labels}")

    target = training_table(name)
    merged = spine
    sources = {spine_table: spine_snap}
    coverage: dict[str, float] = {}
    added: list[str] = []
    for v in views:
        vname = v["name"]
        arrow, snap = _read(ctx, v["source_table"], [v["entity_column"], v["time_column"], *v["features"]])
        sources.setdefault(v["source_table"], snap)
        if sources[v["source_table"]] != snap:  # pragma: no cover — one build reads one snapshot per table
            raise RuntimeError(f"{v['source_table']} changed during the build")
        feats = arrow.to_pandas()
        as_of = f"{vname}{SEPARATOR}as_of"
        renamed = {v["entity_column"]: ent, v["time_column"]: as_of}
        renamed.update({f: f"{vname}{SEPARATOR}{f}" for f in v["features"]})
        feats = feats.rename(columns=renamed).dropna(subset=[ent, as_of])
        try:
            feats[ent] = feats[ent].astype(spine[ent].dtype)
        except (TypeError, ValueError):
            raise ValueError(f"view {vname}: entity column type does not match the spine's {ent}") from None
        cols = [renamed[f] for f in v["features"]]
        lag = pd.Timedelta(seconds=v["availability_lag_s"])
        merged = point_in_time_join(
            merged,
            feats,
            entity=ent,
            label_time=tcol,
            feature_time=as_of,
            availability_lag=lag,
            tolerance=None if v["ttl_s"] is None else pd.Timedelta(seconds=v["ttl_s"]),
            feature_columns=cols,
        ).rename(columns={f"feature_{as_of}": as_of})
        used = merged[as_of].notna()
        # The guarantee itself, checked on the output: nothing used was unavailable at the label time.
        avail = pd.to_datetime(merged.loc[used, as_of], utc=True) + lag
        leaks = int((avail > pd.to_datetime(merged.loc[used, tcol], utc=True)).sum())
        if not ctx.quality(target, f"{vname}: no feature from the future", leaks == 0, leaks, 0):
            raise DataQualityError(f"point-in-time violation in view {vname}")
        coverage[vname] = round(float(used.mean()), 6)
        ctx.quality(target, f"{vname}: coverage", coverage[vname] > 0, coverage[vname], "> 0", warn_only=True)
        ctx.log(f"View {vname} from {v['source_table']}@{snap}: {len(feats)} rows, coverage {coverage[vname]:.1%}")
        added += [as_of, *cols]

    if not ctx.quality(target, "one row per spine row", len(merged) == len(spine), len(merged), len(spine)):
        raise DataQualityError("the join changed the number of rows")

    fields = [spine_arrow.schema.field(c) for c in (ent, tcol, *labels)]
    arrays = [pa.array(merged[f.name].to_numpy(), type=f.type, from_pandas=True) for f in fields]
    for c in added:
        if c.endswith(f"{SEPARATOR}as_of"):
            ts = pa.timestamp("us", tz="UTC")
            arrays.append(pa.array(pd.to_datetime(merged[c], utc=True), type=ts, from_pandas=True))
            fields.append(pa.field(c, ts))
        else:
            arrays.append(pa.array(merged[c].astype("float64").to_numpy(), type=pa.float64(), from_pandas=True))
            fields.append(pa.field(c, pa.float64()))
    out = pa.Table.from_arrays(arrays, schema=pa.schema([f.with_nullable(True) for f in fields]))

    definition = {
        "spine_table": spine_table,
        "entity_column": ent,
        "time_column": tcol,
        "labels": labels,
        "views": views,
    }
    ensure_namespace(ctx.catalog, NAMESPACE, {"comment": "Gold: model inputs and outputs"})
    try:
        tbl = ctx.catalog.load_table(target)
        stale = [f.name for f in tbl.schema().fields if f.name not in out.column_names]
        with tbl.update_schema() as upd:
            upd.union_by_name(out.schema)
            for c in stale:
                upd.delete_column(c)
        tbl = ctx.catalog.load_table(target)
    except NoSuchTableError:
        tbl = ctx.catalog.create_table(
            target,
            schema=out.schema,
            properties={**DEFAULT_TABLE_PROPERTIES, "comment": f"Training set {name} (point-in-time, ADR-0033)"},
        )
    set_properties(tbl, **{"olh.training.definition": json.dumps(definition, sort_keys=True)})
    tbl = ctx.catalog.load_table(target)
    tbl.overwrite(
        conform(out, tbl),
        snapshot_properties={"olh.run_id": ctx.run_id, "olh.training.sources": json.dumps(sources, sort_keys=True)},
    )
    tbl = ctx.catalog.load_table(target)
    ctx.lineage(list(sources), [target])
    ctx.log(f"Wrote {len(out)} rows x {len(out.column_names)} columns to {target}")
    return StepOutcome(
        rows_in=len(spine),
        rows_out=len(out),
        snapshot_id=tbl.current_snapshot().snapshot_id,
        message=json.dumps(
            {"table": target, "rows": len(out), "columns": out.column_names, "coverage": coverage, "sources": sources}
        ),
    )


build_training_set = Pipeline(
    name="build_training_set",
    title="ML: build a point-in-time training set",
    description="Joins feature views onto a label table as of each label's time (no feature from the future) and "
    "writes gld_ml.training_<name>, recording the definition and the snapshots read.",
    domain="ml",
    params=[
        Param("name", "string", "markets_ret5d", "Training set name (writes gld_ml.training_<name>)"),
        Param("spine_table", "string", "gld_markets.fct_daily_features", "Label table <namespace>.<table>"),
        Param("entity_column", "string", "symbol", "Entity column of the label table"),
        Param("time_column", "string", "trade_date", "Time column of the label table (as-of time of each label)"),
        Param("labels", "string", "target_ret_fwd_5d", "Comma-separated label columns (target_*, label_* or y_*)"),
        Param("feature_views", "string", "", "Comma-separated feature view names"),
        Param("spine_snapshot_id", "integer", None, "Read the label table at this Iceberg snapshot (default: current)"),
    ],
    validate=validate,
    steps=[
        Step(
            "build",
            "Point-in-time join of the feature views onto the label rows",
            build,
            inputs=["<spine_table>", "<feature view tables>"],
            outputs=[f"{NAMESPACE}.{PREFIX}<name>"],
        )
    ],
)
