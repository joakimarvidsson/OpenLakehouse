"""Follow a PostgreSQL table through its write-ahead log: inserts, updates and deletions reach Bronze (ADR-0200).

PostgreSQL's own logical decoding says which rows changed; it needs no extension and no service of ours. From the
log we take only the keys. The rows themselves are then read from the table, the same way as in the first copy, so
types are the same, and a change that is seen twice does no harm. A key without a row was deleted. The position in the
log moves only after the change is in Bronze, so a run that stops half-way loses nothing.
"""

from __future__ import annotations

import hashlib
import hmac
import struct
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

import pyarrow as pa
import pyarrow.compute as pc
import sqlalchemy as sa
from openlakehouse.config import get_settings
from openlakehouse.connections import ResolvedConnection
from openlakehouse.lakehouse.tables import conform, set_properties
from openlakehouse.pipelines.base import StepContext, StepOutcome
from pyiceberg.exceptions import NoSuchTableError
from pyiceberg.expressions import In
from sqlalchemy.dialects import postgresql

from . import arrow, bronze, sql
from .params import ParamError

SLOT, SOURCE = "olh.changes.slot", "olh.changes.source"
AT_ONCE = 100_000  # changes to read from the log at once
FULL_COPY_FROM = 50_000  # so many changed keys at once: copying the table is quicker than looking each of them up
KEY_TYPES = ("int2", "int4", "int8", "text", "varchar", "bpchar", "uuid", "date", "numeric", "timestamp", "timestamptz")


# ------------------------------------------------------------------------------------ the log


@dataclass
class Changes:
    """The keys of one table that changed, as the text the log has."""

    keys: set[tuple[str, ...]] = field(default_factory=set)
    emptied: bool = False  # TRUNCATE
    end: str | None = None  # position after the last whole transaction


def _tuple(data: bytes, at: int) -> tuple[list[bytes | None], int]:
    (n,), at = struct.unpack_from(">h", data, at), at + 2
    out: list[bytes | None] = []
    for _ in range(n):
        kind, at = data[at : at + 1], at + 1
        if kind == b"t":
            (size,), at = struct.unpack_from(">i", data, at), at + 4
            out.append(data[at : at + size])
            at += size
        else:  # n: NULL, u: a long value that did not change
            out.append(None)
    return out, at


def _text(data: bytes, at: int) -> tuple[str, int]:
    end = data.index(b"\0", at)
    return data[at:end].decode(), end + 1


def read(messages: Iterable[bytes], schema: str, table: str, key: list[str]) -> Changes:
    """Changed keys of ``schema.table`` in messages of ``pgoutput`` (protocol version 1)."""
    found = Changes()
    ours: dict[int, list[int]] = {}  # number of the relation, and where its key columns are

    def add(places: list[int], row: list[bytes | None]) -> None:
        values = [row[i] for i in places]
        if any(v is None for v in values):
            raise ParamError(f"a change of {schema}.{table} came without its key ({', '.join(key)})")
        found.keys.add(tuple(v.decode() for v in values if v is not None))

    for m in messages:
        kind = m[:1]
        if kind == b"C":
            (end,) = struct.unpack_from(">Q", m, 10)
            found.end = f"{end >> 32:X}/{end & 0xFFFFFFFF:X}"
        elif kind == b"T":
            (n,) = struct.unpack_from(">i", m, 1)
            if any(oid in ours for oid in struct.unpack_from(f">{n}I", m, 6)):
                found.emptied = True
        elif kind in (b"R", b"I", b"U", b"D"):
            (oid,) = struct.unpack_from(">I", m, 1)
            at = 5
            if kind == b"R":
                ours.pop(oid, None)
                ns, at = _text(m, at)
                name, at = _text(m, at)
                if (ns, name) != (schema, table):
                    continue
                (n,), at = struct.unpack_from(">h", m, at + 1), at + 3
                columns = []
                for _ in range(n):
                    column, at = _text(m, at + 1)
                    at += 8
                    columns.append(column)
                if missing := [k for k in key if k not in columns]:
                    raise ParamError(f"the publication leaves out the key column(s) {missing} of {schema}.{table}")
                ours[oid] = [columns.index(k) for k in key]
            elif places := ours.get(oid):
                while at < len(m):  # the old key, if it changed, and the new row
                    row, at = _tuple(m, at + 1)
                    add(places, row)
    return found


# ------------------------------------------------------------------------------------ the database


@dataclass(frozen=True)
class Source:
    schema: str
    table: str
    key: list[str]
    key_types: list[str]


def describe(con: sa.Connection, table: str, publication: str) -> Source:
    """The table and its key, or a message that says what the database's owner has to do."""

    def rows(query: str, **binds: Any) -> list[Any]:
        return list(con.execute(sa.text(query), binds).mappings())

    schema, _, name = table.rpartition(".")
    schema = schema or "public"
    quote = con.dialect.identifier_preparer.quote
    if (level := rows("SELECT current_setting('wal_level') AS level")[0]["level"]) != "logical":
        raise ParamError(f"the database runs with wal_level={level}; following changes needs wal_level=logical")
    about = rows(
        "SELECT c.oid, c.relreplident, row_security_active(c.oid) AS filtered FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = :s AND c.relname = :t",
        s=schema,
        t=name,
    )
    if not about:
        raise ParamError(f"there is no table {schema}.{name}")
    if about[0]["filtered"]:
        raise ParamError(f"row security hides rows of {schema}.{name} from this user, so they would look deleted")
    key = rows(
        "SELECT a.attname, t.typname, format_type(a.atttypid, a.atttypmod) AS type FROM pg_index i "
        "CROSS JOIN LATERAL unnest(i.indkey) WITH ORDINALITY AS k (attnum, place) "
        "JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum JOIN pg_type t ON t.oid = a.atttypid "
        "WHERE i.indrelid = :oid AND i.indisprimary ORDER BY k.place",
        oid=about[0]["oid"],
    )
    if not key:
        raise ParamError(f"{schema}.{name} has no primary key; use ingest_sql, or add a primary key")
    if odd := [k["attname"] for k in key if k["typname"] not in KEY_TYPES]:
        raise ParamError(f"key column(s) {odd} have a type that cannot be followed; possible are {list(KEY_TYPES)}")
    if about[0]["relreplident"] not in ("d", "f", b"d", b"f"):
        raise ParamError(f"run: ALTER TABLE {quote(schema)}.{quote(name)} REPLICA IDENTITY DEFAULT")
    published = rows("SELECT * FROM pg_publication WHERE pubname = :p", p=publication)
    if not published:
        raise ParamError(f"run: CREATE PUBLICATION {quote(publication)} FOR TABLE {quote(schema)}.{quote(name)}")
    if not all(published[0][f"pub{what}"] for what in ("insert", "update", "delete", "truncate")):
        raise ParamError(f"publication {publication} leaves out some kinds of change; it needs all of them")
    member = rows(
        "SELECT * FROM pg_publication_tables WHERE pubname = :p AND schemaname = :s AND tablename = :t",
        p=publication,
        s=schema,
        t=name,
    )
    if not member:
        raise ParamError(
            f"run: ALTER PUBLICATION {quote(publication)} ADD TABLE {quote(schema)}.{quote(name)} (a partitioned "
            "table also needs: SET (publish_via_partition_root = true))"
        )
    if member[0].get("rowfilter"):
        raise ParamError(f"publication {publication} has a filter on the rows of {schema}.{name}; remove it")
    return Source(schema, name, [k["attname"] for k in key], [k["type"] for k in key])


def slot_name(ident: str) -> str:
    """The same for each run of this installation, so a first run that stopped finds its slot again, and different
    from another installation's that follows the same table."""
    mark = hmac.new(get_settings().jwt_secret.get_secret_value().encode(), ident.encode(), hashlib.sha256).hexdigest()[
        :12
    ]
    return f"olh_{ident.split('.')[1][:40]}_{mark}"


def slot_state(con: sa.Connection, slot: str) -> str | None:
    """None: there is none. ``lost``: the database has thrown away the log it needs."""
    found = con.execute(sa.text("SELECT wal_status FROM pg_replication_slots WHERE slot_name = :s"), {"s": slot})
    row = found.first()
    return None if row is None else (row[0] or "lost")


def _call(con: sa.Connection, query: str, **binds: Any) -> list[Any]:
    try:
        return list(con.execute(sa.text(query), binds))
    except sa.exc.DBAPIError as e:
        if getattr(e.orig, "sqlstate", None) == "42501":
            raise ParamError(
                "this user may not read the log. Run: ALTER ROLE <user> REPLICATION (hosted databases have a role to "
                "grant instead, such as rds_replication)"
            ) from None
        raise


def create_slot(con: sa.Connection, slot: str) -> None:
    _call(con, "SELECT pg_create_logical_replication_slot(:s, 'pgoutput')", s=slot)


def drop_slot(con: sa.Connection, slot: str) -> None:
    if slot_state(con, slot) is not None:
        _call(con, "SELECT pg_drop_replication_slot(:s)", s=slot)


# ------------------------------------------------------------------------------------ the pipeline


def _fetch(conn: ResolvedConnection, src: Source, keys: list[tuple[str, ...]] | None, chunk_size: int) -> pa.Table:
    """The rows as they are now: all of them, or those with these keys."""
    only = None
    if keys is not None:
        quote = postgresql.dialect().identifier_preparer.quote
        names = ", ".join(quote(k) for k in src.key)
        lists = ", ".join(f"CAST(CAST(:olh_k{i} AS text[]) AS {t}[])" for i, t in enumerate(src.key_types))
        only = sa.text(f"({names}) IN (SELECT * FROM unnest({lists}))").bindparams(
            **{f"olh_k{i}": [k[i] for k in keys] for i in range(len(src.key))}
        )
    chunks = sql.extract(
        conn,
        table=f"{src.schema}.{src.table}",
        query=None,
        incremental_column=None,
        watermark=None,
        chunk_size=chunk_size,
        only=only,
    )
    return arrow.concat(chunks)


def _place(tbl: Any, src: Source, keys: list[tuple[str, ...]]) -> tuple[In, pa.Table | None]:
    """Which rows of the Bronze table make place, and those among them that have to come back.

    A filter on thousands of keys of several columns is slow, one on many values of a column is not. So with several
    columns we take the column that tells most of the keys apart, and keep the rows that only share its value."""
    schema = tbl.schema().as_arrow()
    changed = pa.table(
        {k: pa.array([row[i] for row in keys], pa.string()).cast(schema.field(k).type) for i, k in enumerate(src.key)}
    )
    column = max(src.key, key=lambda k: pc.count_distinct(changed[k]).as_py())
    place = In(column, changed[column].unique().to_pylist())
    if len(src.key) == 1:
        return place, None
    return place, tbl.scan(row_filter=place).to_arrow().cast(schema).join(changed, src.key, join_type="left anti")


def _copy(ctx: StepContext, ident: str, uri: str, conn: ResolvedConnection, src: Source, slot: str) -> int:
    data = _fetch(conn, src, None, ctx.params["chunk_size"])
    marks = {SLOT: slot, SOURCE: uri}
    if data.num_columns:
        bronze.write(ctx, ident, data, mode="replace", merge_keys=[], source_uri=uri, properties=marks)
    else:  # without rows we do not learn the columns
        try:
            tbl = ctx.catalog.load_table(ident)
        except NoSuchTableError:
            raise ParamError(f"{src.schema}.{src.table} has no rows yet; follow it once it has some") from None
        tbl.overwrite(tbl.schema().as_arrow().empty_table(), snapshot_properties={"olh.run_id": ctx.run_id})
        ctx.log(f"{uri} is empty, and so is {ident} now")
    set_properties(ctx.catalog.load_table(ident), **marks)
    return data.num_rows


def _apply(ctx: StepContext, ident: str, uri: str, src: Source, keys: list[tuple[str, ...]], rows: pa.Table) -> int:
    """Put the rows in the place of those with the same keys, in one commit. Returns how many keys have no row."""
    tbl = ctx.catalog.load_table(ident)
    batch = tbl.schema().as_arrow().empty_table()
    if rows.num_rows:
        batch = conform(bronze.with_metadata(rows, uri, ctx.run_id), tbl)
    place, back = _place(tbl, src, keys)
    if back is not None:
        batch = pa.concat_tables([batch, conform(back, tbl)])
    tbl.overwrite(batch, overwrite_filter=place, snapshot_properties={"olh.run_id": ctx.run_id})
    return len(keys) - rows.num_rows


def follow(ctx: StepContext, conn: ResolvedConnection, ident: str, table: str, publication: str) -> StepOutcome:
    uri = sql.source_uri(conn, table, None)
    try:
        props: dict[str, str] | None = dict(ctx.catalog.load_table(ident).properties)
    except NoSuchTableError:
        props = None
    if props is not None and props.get(SOURCE) != uri:
        raise ParamError(f"{ident} does not follow {uri}, so it holds something else; choose another table")
    slot = (props or {}).get(SLOT) or slot_name(ident)
    engine = sql.engine_for(conn).execution_options(isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as con:
            if ctx.params.get("stop"):
                drop_slot(con, slot)
                if props is not None:
                    set_properties(ctx.catalog.load_table(ident), **{SLOT: ""})
                return StepOutcome(message=f"stopped following {uri}; {ident} stays as it is")
            for setting in ("timezone = 'UTC'", "datestyle = 'ISO'", "statement_timeout = '15min'"):
                con.execute(sa.text(f"SET {setting}"))
            src = describe(con, table, publication)
            copied = _start(ctx, conn, con, ident, uri, src, slot, following=bool(props and props.get(SLOT)))
            return _catch_up(ctx, conn, con, ident, uri, src, slot, publication, copied)
    finally:
        engine.dispose()


def _start(
    ctx: StepContext,
    conn: ResolvedConnection,
    con: sa.Connection,
    ident: str,
    uri: str,
    src: Source,
    slot: str,
    *,
    following: bool,
) -> int | None:
    """Copy the whole table if we have no copy whose changes the database still has. The slot comes first, so that
    what changes during the copy is in the log."""
    state = slot_state(con, slot)
    if following and state not in (None, "lost"):
        return None
    if following:
        ctx.log("The database no longer has all changes since the last run, so the table is copied again", "WARN")
    if state == "lost":
        drop_slot(con, slot)
    if state in (None, "lost"):
        create_slot(con, slot)
    try:
        return _copy(ctx, ident, uri, conn, src, slot)
    except Exception:
        drop_slot(con, slot)  # nobody would read it, and the database would keep its log for it
        raise


def _catch_up(
    ctx: StepContext,
    conn: ResolvedConnection,
    con: sa.Connection,
    ident: str,
    uri: str,
    src: Source,
    slot: str,
    publication: str,
    copied: int | None,
) -> StepOutcome:
    changed = written = gone = 0
    until = con.execute(sa.text("SELECT pg_current_wal_flush_lsn()::text")).scalar_one()
    last = False
    while not last:
        messages = _call(
            con,
            "SELECT data FROM pg_logical_slot_peek_binary_changes(:s, CAST(:until AS pg_lsn), :n, "
            "'proto_version', '1', 'publication_names', :p)",
            s=slot,
            until=until,
            n=AT_ONCE,
            p='"' + publication.replace('"', '""') + '"',
        )
        last = len(messages) < AT_ONCE
        found = read((bytes(m[0]) for m in messages), src.schema, src.table, src.key)
        keys = sorted(found.keys)
        rows = None
        if keys and not found.emptied and len(keys) <= FULL_COPY_FROM:
            rows = _fetch(conn, src, keys, ctx.params["chunk_size"])
            known = {f.name for f in ctx.catalog.load_table(ident).schema().fields}
            if new := sorted(set(rows.column_names) - known):
                ctx.log(f"New column(s) {new}: older rows can have a value there too, so the table is copied again")
                rows = None
        if rows is not None:
            missing = _apply(ctx, ident, uri, src, keys, rows)
            ctx.log(f"{len(keys)} changed key(s): {rows.num_rows} with a row, {missing} without")
            changed, written, gone = changed + len(keys), written + rows.num_rows, gone + missing
        elif keys or found.emptied:
            copied = _copy(ctx, ident, uri, conn, src, slot)
        # Only now may the database forget these changes. Those of other tables count too, or its log would grow.
        to = until if last else found.end
        _call(con, "SELECT pg_replication_slot_advance(:s, CAST(:to AS pg_lsn))", s=slot, to=to)
    ctx.lineage([uri[:256]], [ident])
    snap = ctx.catalog.load_table(ident).current_snapshot()
    said = [f"copied the whole table: {copied} rows"] if copied is not None else []
    if changed or copied is None:
        said.append(f"{written} rows changed or new, {gone} deleted" if changed else "no changes")
    return StepOutcome(
        rows_in=changed + (copied or 0),
        rows_out=written + (copied or 0),
        snapshot_id=snap.snapshot_id if snap else None,
        message=", ".join(said),
    )
