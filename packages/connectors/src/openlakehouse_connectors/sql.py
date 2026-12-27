"""SQL database extraction (PostgreSQL, MySQL) with dlt's ``sql_table`` (pyarrow backend)."""

from __future__ import annotations

import hashlib
from typing import Any

import pyarrow as pa
import sqlalchemy as sa
from openlakehouse.connections import ResolvedConnection

from .params import ParamError

QUERY_TABLE = "olh_query"


def engine_for(conn: ResolvedConnection) -> sa.Engine:
    args: dict[str, Any] = dict(conn.connect_args())
    if conn.kind == "postgres":
        # Belt and braces: the session is read-only even if the configured user may write.
        args["options"] = "-c default_transaction_read_only=on"
    return sa.create_engine(conn.sqlalchemy_url(), connect_args=args, poolclass=sa.pool.NullPool)


def source_uri(conn: ResolvedConnection, table: str | None, query: str | None) -> str:
    if table:
        return conn.public_uri(table)
    digest = hashlib.sha256((query or "").encode()).hexdigest()[:12]
    return conn.public_uri(f"query/{digest}")


def extract(
    conn: ResolvedConnection,
    *,
    table: str | None,
    query: str | None,
    incremental_column: str | None,
    watermark: Any,
    chunk_size: int,
    only: Any = None,
) -> list[pa.Table]:
    """``only`` is a condition on the rows of a table (used to follow its changes)."""
    from dlt.sources.sql_database import sql_table

    engine = engine_for(conn)
    try:
        if table:
            schema, _, name = table.rpartition(".")

            def adapt(q: Any, t: sa.Table) -> Any:
                if only is not None:
                    q = q.where(only)
                if not incremental_column:
                    return q
                if incremental_column not in t.c:
                    raise ParamError(f"incremental_column {incremental_column!r} is not a column of {table}")
                col = t.c[incremental_column]
                if watermark is not None:
                    q = q.where(col > watermark)
                return q.order_by(col)

            res = sql_table(
                credentials=engine,
                table=name,
                schema=schema or None,
                backend="pyarrow",
                chunk_size=chunk_size,
                reflection_level="full",
                query_adapter_callback=adapt,
            )
        else:
            md = sa.MetaData()
            sa.Table(QUERY_TABLE, md)  # placeholder: skips reflection; types are inferred from the data
            sql = f"SELECT * FROM ({query}) AS olh_src"
            binds: dict[str, Any] = {}
            if incremental_column:
                col = engine.dialect.identifier_preparer.quote(incremental_column)
                if watermark is not None:
                    sql += f" WHERE {col} > :olh_watermark"
                    binds["olh_watermark"] = watermark
                sql += f" ORDER BY {col}"
            text = sa.text(sql).bindparams(**binds) if binds else sa.text(sql)
            res = sql_table(
                credentials=engine,
                table=QUERY_TABLE,
                metadata=md,
                backend="pyarrow",
                chunk_size=chunk_size,
                reflection_level="minimal",
                query_adapter_callback=lambda q, t: text,
            )
        return [t for t in res if isinstance(t, pa.Table)]
    finally:
        engine.dispose()
