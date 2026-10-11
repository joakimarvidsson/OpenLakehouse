"""Turn extracted records/batches into Arrow tables Iceberg can store (Bronze keeps data as delivered).

* Nested JSON objects and Arrow structs are flattened into ``parent__child`` columns (dlt's naming); lists
  and anything still nested are kept as JSON text, so later pages can't conflict on struct shapes.
* Arrow types without an Iceberg equivalent are widened: unsigned/small ints → int32/int64,
  ns/s/ms timestamps → µs, all-null columns → string, dictionaries decoded, nested → JSON text.
* Columns whose values have mixed types across records fall back to strings.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

import pyarrow as pa
import pyarrow.compute as pc

from .params import METADATA_COLUMNS, ParamError

SEP = "__"


def _json_default(o: Any) -> str:
    return str(o)


def flatten(record: dict[str, Any], prefix: str = "", out: dict[str, Any] | None = None) -> dict[str, Any]:
    out = {} if out is None else out
    for k, v in record.items():
        key = f"{prefix}{SEP}{k}" if prefix else str(k)
        if isinstance(v, dict):
            if v:
                flatten(v, key, out)
            else:
                out[key] = None
        elif isinstance(v, (list, tuple)):
            out[key] = json.dumps(v, default=_json_default, separators=(",", ":"))
        else:
            out[key] = v
    return out


def records_to_arrow(records: Iterable[dict[str, Any]]) -> pa.Table:
    rows = [flatten(r) if isinstance(r, dict) else {"value": r} for r in records]
    names: dict[str, None] = {}
    for r in rows:
        for k in r:
            names.setdefault(k, None)
    arrays, fields = [], []
    for name in names:
        values = [r.get(name) for r in rows]
        try:
            arr = pa.array(values)
        except (pa.ArrowInvalid, pa.ArrowTypeError, OverflowError):
            arr = pa.array([None if v is None else (v if isinstance(v, str) else json.dumps(v)) for v in values])
        arrays.append(arr)
        fields.append(pa.field(name, arr.type))
    return pa.Table.from_arrays(arrays, schema=pa.schema(fields)) if fields else pa.table({})


def _to_json_text(arr: pa.ChunkedArray | pa.Array) -> pa.Array:
    return pa.array([None if v is None else json.dumps(v, default=_json_default) for v in arr.to_pylist()], pa.string())


def _target_type(t: pa.DataType) -> pa.DataType | None:
    """Iceberg-compatible type for ``t``, or None to serialise as JSON text."""
    if pa.types.is_null(t):
        return pa.string()
    if pa.types.is_dictionary(t):
        return _target_type(t.value_type) or pa.string()
    if pa.types.is_boolean(t) or pa.types.is_int32(t) or pa.types.is_int64(t):
        return t
    if pa.types.is_int8(t) or pa.types.is_int16(t) or pa.types.is_uint8(t) or pa.types.is_uint16(t):
        return pa.int32()
    if pa.types.is_uint32(t) or pa.types.is_uint64(t):
        return pa.int64()
    if pa.types.is_float16(t):
        return pa.float32()
    if pa.types.is_floating(t):
        return t
    if pa.types.is_decimal(t):
        return t if t.precision <= 38 else pa.string()
    if pa.types.is_string(t) or pa.types.is_large_string(t) or pa.types.is_string_view(t):
        return pa.string()
    if pa.types.is_binary(t) or pa.types.is_large_binary(t) or pa.types.is_fixed_size_binary(t):
        return pa.binary()
    if pa.types.is_timestamp(t):
        return pa.timestamp("us", tz="UTC" if t.tz else None)
    if pa.types.is_date(t):
        return pa.date32()
    if pa.types.is_time(t):
        return pa.time64("us")
    if pa.types.is_duration(t):
        return pa.int64()
    return None


def flatten_structs(table: pa.Table) -> pa.Table:
    """Expand struct columns into ``parent__child`` columns (same convention as JSON records)."""
    while any(pa.types.is_struct(f.type) for f in table.schema):
        names, cols = [], []
        for name, col in zip(table.column_names, table.columns, strict=True):
            if pa.types.is_struct(col.type):
                for i in range(col.type.num_fields):
                    names.append(f"{name}{SEP}{col.type.field(i).name}")
                    cols.append(pc.struct_field(col, [i]))
            else:
                names.append(name)
                cols.append(col)
        table = pa.Table.from_arrays(cols, names=names)
    return table


def sanitize(table: pa.Table) -> pa.Table:
    """Cast every column to an Iceberg-storable type and make all fields nullable."""
    table = flatten_structs(table)
    reserved = set(table.column_names) & set(METADATA_COLUMNS)
    if reserved:
        raise ParamError(f"source columns {sorted(reserved)} clash with Bronze ingestion metadata columns")
    if len(set(table.column_names)) != len(table.column_names):
        raise ParamError("source has duplicate column names")
    cols, fields = [], []
    for name, col in zip(table.column_names, table.columns, strict=True):
        t = col.type
        tgt = _target_type(t)
        if tgt is None:
            arr: Any = _to_json_text(col)
            tgt = pa.string()
        elif pa.types.is_dictionary(t):
            arr = col.cast(t.value_type).cast(tgt)
        elif pa.types.is_duration(t):
            arr = pc.cast(col, pa.int64())
        elif pa.types.is_uint64(t):
            arr = col.cast(tgt)  # safe cast: raises if a value exceeds int64
        elif pa.types.is_timestamp(t) and t.unit == "ns":
            arr = col.cast(tgt, safe=False)  # sub-microsecond precision is dropped
        else:
            arr = col.cast(tgt)
        cols.append(arr)
        fields.append(pa.field(name, tgt, nullable=True))
    return pa.Table.from_arrays(cols, schema=pa.schema(fields))


def concat(tables: list[pa.Table]) -> pa.Table:
    tables = [t for t in tables if t.num_columns]
    if not tables:
        return pa.table({})
    return pa.concat_tables([sanitize(t) for t in tables], promote_options="permissive")
