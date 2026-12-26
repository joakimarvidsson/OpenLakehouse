"""Change the columns of a table, and go back (ADR-0094).

Every change is one Iceberg commit that writes no data files. A dropped column stays in the files, so going back to an
earlier set of columns shows its values again for the rows that were not rewritten since.
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field
from pyiceberg.catalog.rest import RestCatalog
from pyiceberg.exceptions import ResolveError, ValidationError
from pyiceberg.schema import Schema, promote
from pyiceberg.table import Table
from pyiceberg.table.update import AssertCurrentSchemaId, AssertTableUUID, SetCurrentSchemaUpdate
from pyiceberg.types import (
    BinaryType,
    BooleanType,
    DateType,
    DecimalType,
    DoubleType,
    FloatType,
    IcebergType,
    IntegerType,
    LongType,
    StringType,
    TimestampType,
    TimestamptzType,
)

NAME = re.compile(r"[a-z_][a-z0-9_]{0,127}")
DECIMAL = re.compile(r"decimal\(\s*(\d{1,2})\s*,\s*(\d{1,2})\s*\)")
TYPES: dict[str, IcebergType] = {
    "boolean": BooleanType(),
    "int": IntegerType(),
    "long": LongType(),
    "float": FloatType(),
    "double": DoubleType(),
    "string": StringType(),
    "date": DateType(),
    "timestamp": TimestampType(),
    "timestamptz": TimestamptzType(),
    "binary": BinaryType(),
}


class ColumnError(ValueError):
    """The change is not possible; the message says why."""


class AddColumn(BaseModel):
    op: Literal["add"]
    name: str = Field(max_length=128)
    type: str = Field(max_length=32, description=f"{', '.join(TYPES)} or decimal(precision,scale)")
    doc: str | None = Field(None, max_length=500)


class RenameColumn(BaseModel):
    op: Literal["rename"]
    name: str = Field(max_length=255)
    to: str = Field(max_length=128)


class WidenColumn(BaseModel):
    op: Literal["widen"]
    name: str = Field(max_length=255)
    type: str = Field(max_length=32, description="int to long, float to double, or a decimal with more digits")


class DropColumn(BaseModel):
    op: Literal["drop"]
    name: str = Field(max_length=255)


Change = Annotated[AddColumn | RenameColumn | WidenColumn | DropColumn, Field(discriminator="op")]


def parse_type(text: str) -> IcebergType:
    text = text.strip().lower()
    if text in TYPES:
        return TYPES[text]
    m = DECIMAL.fullmatch(text)
    if m and 1 <= int(m[1]) <= 38 and int(m[2]) <= int(m[1]):
        return DecimalType(int(m[1]), int(m[2]))
    raise ColumnError(f"Unknown type {text!r}: use {', '.join(TYPES)} or decimal(precision,scale)")


def _needed(tbl: Table) -> dict[int, str]:
    """Fields that the layout or the identity of the table rests on, by id, with the reason."""
    out = dict.fromkeys(tbl.schema().identifier_field_ids, "identifies the rows")
    out |= dict.fromkeys((f.source_id for f in tbl.sort_order().fields), "sorts the table")
    for spec in tbl.specs().values():  # files of an earlier partitioning still need its column
        out |= dict.fromkeys((f.source_id for f in spec.fields), "partitions the table")
    return out


def check(tbl: Table, changes: list[Change]) -> None:
    """Refuse what cannot work or cannot be undone. Each column takes one change at a time."""
    if not changes:
        raise ColumnError("No changes")
    fields = {f.name: f for f in tbl.schema().fields}
    names = [c.name for c in changes]
    twice = sorted({n for n in names if names.count(n) > 1})
    if twice:
        raise ColumnError(f"More than one change to {', '.join(twice)}")
    needed = _needed(tbl)
    after = {n.lower() for n in fields}
    new: list[str] = []
    for c in changes:
        if c.op == "add":
            parse_type(c.type)
            new.append(c.name)
            continue
        field = fields.get(c.name)
        if field is None:
            raise ColumnError(f"There is no column {c.name}")
        if c.op == "rename":
            after.discard(c.name.lower())
            new.append(c.to)
        elif c.op == "drop":
            after.discard(c.name.lower())
            if field.field_id in needed:
                raise ColumnError(f"{c.name} cannot be dropped: it {needed[field.field_id]}")
        else:
            to = parse_type(c.type)
            try:
                wider = field.field_type != to and promote(field.field_type, to) == to
            except ResolveError:
                wider = False
            if not wider:
                raise ColumnError(
                    f"{c.name} cannot change from {field.field_type} to {to}: only int to long, float to double, and "
                    "decimals with more digits and the same scale keep the stored values"
                )
    for n in new:
        if not NAME.fullmatch(n):
            raise ColumnError(f"Invalid column name {n!r}: use lowercase letters, digits and underscores")
        if n.lower() in after:
            raise ColumnError(f"There is already a column {n}")
        after.add(n.lower())
    if not after:
        raise ColumnError("A table needs at least one column")


def apply(tbl: Table, changes: list[Change]) -> None:
    """One commit. The catalog refuses it when someone else changed the columns meanwhile."""
    check(tbl, changes)
    try:
        with tbl.update_schema() as us:
            for c in changes:  # drops first, so that a new column can take the name of a dropped one
                if c.op == "drop":
                    us.delete_column((c.name,))
            for c in changes:
                if c.op == "rename":
                    us.rename_column((c.name,), c.to)
                elif c.op == "widen":
                    us.update_column((c.name,), field_type=parse_type(c.type))
                elif c.op == "add":
                    us.add_column((c.name,), parse_type(c.type), doc=c.doc or None)
    except (ValueError, ValidationError) as e:
        raise ColumnError(str(e)) from e


def differences(now: Schema, then: Schema) -> list[str]:
    """What going from ``now`` back to ``then`` does, in words."""
    a, b = ({f.field_id: f for f in s.fields} for s in (now, then))
    out = [f"brings back {f.name}" for i, f in b.items() if i not in a]
    out += [f"removes {f.name}" for i, f in a.items() if i not in b]
    for i, f in b.items():
        if i not in a:
            continue
        if a[i].name != f.name:
            out.append(f"renames {a[i].name} to {f.name}")
        if a[i].field_type != f.field_type:
            out.append(f"changes {f.name} from {a[i].field_type} to {f.field_type}")
        if (a[i].doc or "") != (f.doc or ""):
            out.append(f"changes the description of {f.name}")
    return out


def _blocked(tbl: Table, then: Schema) -> str | None:
    """Why the files of this table cannot be read with an earlier schema, if so."""
    needed = _needed(tbl)
    ids = {f.field_id for f in then.fields}
    for f in tbl.schema().fields:
        if f.field_id in needed and f.field_id not in ids:
            return f"{f.name} {needed[f.field_id]} now"
    schemas = tbl.schemas()
    used = {s.schema_id for s in tbl.metadata.snapshots if s.schema_id is not None}
    for written in (schemas[i] for i in used if i in schemas):
        fields = {f.field_id: f for f in written.fields}
        for f in then.fields:
            w = fields.get(f.field_id)
            if w is None:
                if f.required:
                    return f"{f.name} is required, and there are rows without it"
                continue
            try:
                ok = w.field_type == f.field_type or promote(w.field_type, f.field_type) == f.field_type
            except ResolveError:
                ok = not w.field_type.is_primitive  # nested columns are not changed here
            if not ok:
                return f"{f.name} already has {w.field_type} values, which do not fit in {f.field_type}"
    return None


def earlier(tbl: Table, limit: int = 20) -> list[dict[str, Any]]:
    """Earlier sets of columns, newest first, each with what going back to it does."""
    now = tbl.schema()
    out = []
    for s in sorted(tbl.schemas().values(), key=lambda s: s.schema_id, reverse=True):
        if s.schema_id == now.schema_id:
            continue
        out.append({"schema_id": s.schema_id, "going_back": differences(now, s), "blocked": _blocked(tbl, s)})
    return out[:limit]


def restore(tbl: Table, schema_id: int) -> list[str]:
    then = tbl.schemas().get(schema_id)
    now = tbl.schema()
    if then is None or schema_id == now.schema_id:
        raise ColumnError("There is no such earlier set of columns")
    reason = _blocked(tbl, then)
    if reason:
        raise ColumnError(f"Going back is not possible: {reason}")
    requirements = (
        AssertTableUUID(uuid=tbl.metadata.table_uuid),
        AssertCurrentSchemaId(current_schema_id=now.schema_id),
    )
    catalog: RestCatalog = tbl.catalog  # type: ignore[assignment]
    catalog.commit_table(tbl, requirements, (SetCurrentSchemaUpdate(schema_id=schema_id),))
    return differences(now, then)
