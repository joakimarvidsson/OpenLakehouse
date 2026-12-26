"""Write an extracted batch into a Bronze Iceberg table through the platform's catalog (writer principal).

Schema handling: the table is created from the first batch's Arrow schema (all columns optional).
Later batches may add columns (additive evolution through ``ensure_table``); columns are never
dropped or retyped. Any difference against the existing table is recorded as a warn-only quality
result ("schema drift") on the run.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any

import pyarrow as pa
import pyarrow.compute as pc
from openlakehouse.lakehouse.tables import conform, ensure_namespace, ensure_table, set_properties
from openlakehouse.pipelines.base import StepContext
from pyiceberg.catalog import Catalog
from pyiceberg.exceptions import NoSuchTableError
from pyiceberg.expressions import In

from .params import METADATA_COLUMNS, ParamError

WATERMARK_PREFIX = "olh.watermark."


@dataclass
class WriteResult:
    rows: int
    snapshot_id: int | None
    message: str


def _iceberg_schema(arrow_schema: pa.Schema) -> Any:
    # PyIceberg's own Arrow → Iceberg conversion (assigns fresh field ids on create).
    return Catalog._convert_schema_if_needed(arrow_schema)


def with_metadata(data: pa.Table, source_uri: str, run_id: str) -> pa.Table:
    now = dt.datetime.now(dt.UTC)
    n = data.num_rows
    return (
        data.append_column("_source", pa.array([source_uri] * n, pa.string()))
        .append_column("_batch_id", pa.array([run_id] * n, pa.string()))
        .append_column("_ingested_at", pa.array([now] * n, pa.timestamp("us", tz="UTC")))
    )


def record_drift(ctx: StepContext, ident: str, existing: set[str] | None, data: pa.Table) -> list[str]:
    """Warn-only quality result describing columns added/missing versus the existing table."""
    if existing is None:
        ctx.quality(ident, "schema drift vs existing table", True, "new table", "none", warn_only=True)
        return []
    cols = set(data.column_names)
    added = sorted(cols - existing)
    missing = sorted(existing - cols - set(METADATA_COLUMNS))
    drift = [f"+{c}" for c in added] + [f"-{c}" for c in missing]
    ctx.quality(ident, "schema drift vs existing table", not drift, ", ".join(drift) or "none", "none", warn_only=True)
    if added:
        ctx.log(f"Schema evolution on {ident}: adding columns {added}", "WARN")
    if missing:
        ctx.log(f"Columns absent from this batch are written as NULL: {missing}", "WARN")
    return drift


def dedupe_keys(ctx: StepContext, ident: str, data: pa.Table, keys: list[str]) -> pa.Table:
    """Drop rows with NULL keys and keep the last row per key (sources may repeat a key within a batch)."""
    missing = [k for k in keys if k not in data.column_names]
    if missing:
        raise ParamError(f"merge_keys {missing} are not columns of the source data")
    mask = None
    for k in keys:
        m = pc.is_valid(data[k])
        mask = m if mask is None else pc.and_(mask, m)
    null_keys = data.num_rows - (pc.sum(mask).as_py() or 0)
    ctx.quality(ident, f"merge keys not null ({', '.join(keys)})", null_keys == 0, null_keys, 0, warn_only=True)
    if null_keys:
        data = data.filter(mask)
    idx = pa.array(range(data.num_rows), pa.int64())
    last = (
        data.select(keys)
        .append_column("__i", idx)
        .group_by(keys, use_threads=False)
        .aggregate([("__i", "max")])
        .column("__i_max")
    )
    dups = data.num_rows - len(last)
    ctx.quality(ident, f"merge keys unique in batch ({', '.join(keys)})", dups == 0, dups, 0, warn_only=True)
    if dups:
        data = data.take(last)
    return data


def write(
    ctx: StepContext,
    ident: str,
    data: pa.Table,
    *,
    mode: str,
    merge_keys: list[str],
    source_uri: str,
    properties: dict[str, str] | None = None,
    instead_of: tuple[str, list[str]] | None = None,
) -> WriteResult:
    """Append/replace/merge ``data`` (already sanitised) into Bronze table ``ident`` and record lineage.

    ``instead_of`` is a column with values: with ``append``, the rows that have them make place for the new ones."""
    cat = ctx.catalog
    ns = ident.split(".")[0]
    ensure_namespace(cat, ns, {"comment": "Bronze: raw data landed by ingestion connectors"})
    try:
        existing: set[str] | None = {f.name for f in cat.load_table(ident).schema().fields}
    except NoSuchTableError:
        existing = None
    if existing is None and data.num_columns == 0:
        ctx.quality(ident, "batch is non-empty", False, 0, "> 0", warn_only=True)
        ctx.log(f"Source returned no data and {ident} does not exist yet; nothing written", "WARN")
        return WriteResult(0, None, "no data; table not created")
    record_drift(ctx, ident, existing, data)
    if mode == "merge" and data.num_rows:
        data = dedupe_keys(ctx, ident, data, merge_keys)
    full = with_metadata(data, source_uri, ctx.run_id)
    props = {"comment": f"Bronze: landed from {source_uri}"[:255], "olh.connector": ctx.pipeline, **(properties or {})}
    tbl = ensure_table(cat, ident, _iceberg_schema(full.schema), properties=props)
    if existing is not None and mode == "merge":
        id_cols = set(merge_keys)
        if not id_cols <= {f.name for f in tbl.schema().fields}:
            raise ParamError(f"merge_keys {sorted(id_cols)} are not all columns of {ident}")
    ctx.quality(ident, "batch is non-empty", data.num_rows > 0, data.num_rows, "> 0", warn_only=True)
    snap_props = {"olh.run_id": ctx.run_id}
    batch = conform(full, tbl)
    if mode == "replace":
        tbl.overwrite(batch, snapshot_properties=snap_props)
        msg = f"replaced with {batch.num_rows} rows"
    elif not batch.num_rows:
        msg = "no new rows"
    elif mode == "append" and instead_of and existing is not None:
        column, values = instead_of
        if column not in existing:
            raise ParamError(f"{ident} has no column {column}, so it holds something else; choose another table")
        tbl.overwrite(batch, overwrite_filter=In(column, values), snapshot_properties=snap_props)
        msg = f"wrote {batch.num_rows} rows"
    elif mode == "append":
        tbl.append(batch, snapshot_properties=snap_props)
        msg = f"appended {batch.num_rows} rows"
    else:
        res = tbl.upsert(batch, join_cols=merge_keys)
        msg = f"merged: {res.rows_inserted} inserted, {res.rows_updated} updated"
    tbl = cat.load_table(ident)
    ctx.log(f"{ident}: {msg}")
    ctx.lineage([source_uri[:256]], [ident])
    snap = tbl.current_snapshot()
    return WriteResult(batch.num_rows, snap.snapshot_id if snap else None, msg)


# ------------------------------------------------------------------------------- watermarks
def _wm_keys(column: str) -> tuple[str, str]:
    return f"{WATERMARK_PREFIX}{column}", f"{WATERMARK_PREFIX}{column}.type"


def read_watermark(catalog: Catalog, ident: str, column: str) -> Any:
    try:
        props = catalog.load_table(ident).properties
    except NoSuchTableError:
        return None
    k, kt = _wm_keys(column)
    raw, typ = props.get(k), props.get(kt, "string")
    if raw is None:
        return None
    if typ == "int":
        return int(raw)
    if typ == "float":
        return float(raw)
    if typ == "timestamp":
        return dt.datetime.fromisoformat(raw)
    if typ == "date":
        return dt.date.fromisoformat(raw)
    return raw


def max_value(data: pa.Table, column: str) -> Any:
    if column not in data.column_names:
        raise ParamError(f"incremental_column {column!r} is not a column of the source data")
    if not data.num_rows:
        return None
    return pc.max(data[column]).as_py()


def save_watermark(catalog: Catalog, ident: str, column: str, value: Any) -> None:
    if value is None:
        return
    if isinstance(value, bool):
        raise ParamError("incremental_column cannot be boolean")
    if isinstance(value, int):
        typ, raw = "int", str(value)
    elif isinstance(value, float):
        typ, raw = "float", repr(value)
    elif isinstance(value, dt.datetime):
        typ, raw = "timestamp", value.isoformat()
    elif isinstance(value, dt.date):
        typ, raw = "date", value.isoformat()
    else:
        typ, raw = "string", str(value)
    k, kt = _wm_keys(column)
    set_properties(catalog.load_table(ident), **{k: raw, kt: typ})
