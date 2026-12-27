"""Helpers for writing Iceberg tables from pipelines (PyIceberg)."""

from __future__ import annotations

import hashlib
import json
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


# Table property: which descriptions a pipeline wrote, as {column or "" for the table: hash of the text} (ADR-0214).
DESCRIBED = "olh.described"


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
    """Load the table, creating it if missing. New columns are added (evolution), and descriptions follow the pipeline
    where no person has changed them."""
    try:
        tbl = catalog.load_table(identifier)
    except NoSuchTableError:
        comment = (properties or {}).get("comment")
        ours = {DESCRIBED: json.dumps({"": _hash(comment)})} if comment else {}
        kwargs: dict[str, Any] = {
            "schema": schema,
            "properties": {**DEFAULT_TABLE_PROPERTIES, **(properties or {}), **ours},
        }
        if partition_spec is not None:
            kwargs["partition_spec"] = partition_spec
        if sort_order is not None:
            kwargs["sort_order"] = sort_order
        return catalog.create_table(identifier, **kwargs)
    existing = {f.name for f in tbl.schema().fields}
    missing = [f for f in schema.fields if f.name not in existing]
    docs, changed = _descriptions(tbl, schema, properties or {})
    if missing or docs or changed:
        with tbl.transaction() as tx:
            if missing or docs:
                with tx.update_schema() as upd:
                    for f in missing:
                        upd.add_column(f.name, f.field_type, doc=f.doc)
                    for name, doc in docs.items():
                        upd.update_column(name, doc=doc)
            if changed:
                tx.set_properties(changed)
        tbl = catalog.load_table(identifier)
    return tbl


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def _descriptions(tbl: Table, schema: Schema, properties: dict[str, str]) -> tuple[dict[str, str], dict[str, str]]:
    """Descriptions of columns to change, and properties to set. A text belongs to the pipeline when it is the one that
    a pipeline wrote last or, in a table from before that was noted, the one that the column began with. What a person
    wrote or took away stays."""
    written: dict[str, str] = json.loads(tbl.properties.get(DESCRIBED, "{}"))
    began: dict[str, str] = {}
    for old in sorted(tbl.schemas().values(), key=lambda x: x.schema_id):
        for f in old.fields:
            began.setdefault(f.name, _hash(f.doc or ""))
    now, wanted = {f.name: f.doc or "" for f in tbl.schema().fields}, {f.name: f.doc for f in schema.fields if f.doc}
    docs = {
        name: doc
        for name, doc in wanted.items()
        if name in now and now[name] != doc and _hash(now[name]) == written.get(name, began[name])
    }
    noted = written | {name: _hash(doc) for name, doc in docs.items()}
    changed = {}
    if comment := properties.get("comment"):
        has = tbl.properties.get("comment", "")
        if has != comment and written.get("") == _hash(has):
            changed["comment"] = comment
        if has == comment or "comment" in changed:
            noted[""] = _hash(comment)
    if noted != written:
        changed[DESCRIBED] = json.dumps(noted, sort_keys=True)
    return docs, changed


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
