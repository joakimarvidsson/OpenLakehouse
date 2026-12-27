"""Helpers for writing Iceberg tables from pipelines (PyIceberg)."""

from __future__ import annotations

from typing import Any

import pyarrow as pa
from pyiceberg.catalog import Catalog
from pyiceberg.exceptions import NamespaceAlreadyExistsError, NoSuchTableError
from pyiceberg.partitioning import PartitionSpec
from pyiceberg.schema import Schema
from pyiceberg.table import Table
from pyiceberg.table.sorting import SortOrder

# ADR-0002: v2 tables, merge-on-read row-level changes (DuckDB/Trino friendly), zstd Parquet.
DEFAULT_TABLE_PROPERTIES = {
    "format-version": "2",
    "write.delete.mode": "merge-on-read",
    "write.update.mode": "merge-on-read",
    "write.merge.mode": "merge-on-read",
    "write.parquet.compression-codec": "zstd",
}


def ensure_namespace(catalog: Catalog, namespace: str, properties: dict[str, str] | None = None) -> None:
    try:
        catalog.create_namespace(namespace, properties or {})
    except NamespaceAlreadyExistsError:
        comment = (properties or {}).get("comment")
        # A schema that came back with ``rebuild-catalog`` (ADR-0182) has lost its comment. What a person wrote stays.
        if comment and not catalog.load_namespace_properties(namespace).get("comment"):
            catalog.update_namespace_properties(namespace, updates={"comment": comment})


def ensure_table(
    catalog: Catalog,
    identifier: str,
    schema: Schema,
    partition_spec: PartitionSpec | None = None,
    sort_order: SortOrder | None = None,
    properties: dict[str, str] | None = None,
) -> Table:
    """Load the table, creating it if missing. Additive schema changes are applied (evolution)."""
    try:
        tbl = catalog.load_table(identifier)
    except NoSuchTableError:
        kwargs: dict[str, Any] = {"schema": schema, "properties": {**DEFAULT_TABLE_PROPERTIES, **(properties or {})}}
        if partition_spec is not None:
            kwargs["partition_spec"] = partition_spec
        if sort_order is not None:
            kwargs["sort_order"] = sort_order
        return catalog.create_table(identifier, **kwargs)
    existing = {f.name for f in tbl.schema().fields}
    missing = [f for f in schema.fields if f.name not in existing]
    if missing:
        with tbl.update_schema() as upd:
            for f in missing:
                upd.add_column(f.name, f.field_type, doc=f.doc)
        tbl = catalog.load_table(identifier)
    return tbl


def conform(arrow: pa.Table, tbl: Table) -> pa.Table:
    """Cast/reorder an Arrow table to the Iceberg table's schema (fails loudly on missing columns). A column that may be
    empty can lack, as after a new version added it. When the data has a column that the table does not know as well,
    it is more likely the same one under another name, and its values would be lost without a word."""
    target = tbl.schema().as_arrow()
    lacking = [name for name in target.names if name not in arrow.column_names]
    unknown = [name for name in arrow.column_names if name not in target.names]
    if lacking and unknown:
        raise ValueError(
            f"the data for {tbl.name()} has {', '.join(map(repr, unknown[:5]))}, which the table does not know, and "
            f"lacks {', '.join(map(repr, lacking[:5]))}"
        )
    cols = []
    for f in target:
        if f.name not in arrow.column_names:
            if f.nullable:
                cols.append(pa.nulls(arrow.num_rows, f.type))
                continue
            raise ValueError(f"column {f.name!r} missing from data for {tbl.name()}")
        cols.append(arrow[f.name].cast(f.type))
    return pa.Table.from_arrays(cols, schema=target)


def set_properties(tbl: Table, **props: str) -> None:
    with tbl.transaction() as tx:
        tx.set_properties(**props)
