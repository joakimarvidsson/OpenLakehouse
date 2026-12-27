"""Generic ingestion pipelines registered under ``openlakehouse.pipelines`` (ADR-0016).

* ``ingest_sql``  – PostgreSQL/MySQL table or SELECT query → Bronze (append/replace/merge, watermark)
* ``ingest_changes`` – inserts, updates and deletions of a PostgreSQL table → Bronze (ADR-0200)
* ``ingest_rest`` – JSON REST API with pagination → Bronze
* ``ingest_file`` – CSV/JSON/JSONL/Parquet from the landing zone, S3 or HTTP → Bronze

They run on the platform executor like any other pipeline, so runs, logs, retries, schedules,
backfills, lineage and quality results come for free. Parameters never contain secrets: sources are
referenced by connection name and resolved at run time. Every error leaving a step is redacted.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pyarrow as pa
from openlakehouse import ai_columns, llm
from openlakehouse.config import get_settings
from openlakehouse.connections import ConnectionConfigError, ResolvedConnection, redact, resolve
from openlakehouse.pipelines.base import Param, Pipeline, Step, StepContext, StepOutcome

from . import arrow, bronze, params

# ----------------------------------------------------------------------------------- framework


class ConnectorError(RuntimeError):
    """A connector failure whose message has been redacted."""


@dataclass(frozen=True)
class ConnectorPipeline(Pipeline):
    """A pipeline whose parameters are validated semantically at submission (422 on bad input)."""

    validator: Any = None

    def resolve_params(self, given: dict[str, Any] | None) -> dict[str, Any]:
        resolved = super().resolve_params(given)
        if self.validator is not None:
            try:
                self.validator(resolved)
            except params.ParamError as e:
                raise ValueError(str(e)) from None
        return resolved


def _connection(name: str | None, kinds: tuple[str, ...]) -> ResolvedConnection:
    if not name:
        raise params.ParamError("connection is required")
    try:
        conn = resolve(name)
    except ConnectionConfigError as e:
        raise params.ParamError(str(e)) from None
    if conn.kind not in kinds:
        raise params.ParamError(f"connection {name!r} is a {conn.kind} connection; expected {'/'.join(kinds)}")
    return conn


def _guarded(fn: Any) -> Any:
    """Run a step and re-raise any failure with secrets removed and the original chain dropped."""

    def step(ctx: StepContext) -> StepOutcome:
        secrets: list[str | None] = []
        try:
            return fn(ctx, secrets)
        except params.ParamError as e:
            raise ConnectorError(redact(str(e), secrets)) from None
        except Exception as e:  # noqa: BLE001 — sanitise every failure before the runner logs it
            raise ConnectorError(redact(f"{type(e).__name__}: {e}", secrets)[:4000]) from None

    step.__name__ = getattr(fn, "__name__", "step")
    return step


def _target_params() -> list[Param]:
    return [
        Param("target_namespace", "string", None, "Bronze namespace to write to (must start with brz_)"),
        Param("target_table", "string", None, "Bronze table name"),
        Param("mode", "string", "append", "append | replace | merge"),
        Param("merge_keys", "string", None, "Comma-separated key columns (mode=merge only)"),
    ]


def _check_target(p: dict[str, Any]) -> tuple[str, str, list[str]]:
    ident = params.target(p.get("target_namespace"), p.get("target_table"))
    mode, keys = params.mode(p.get("mode"), p.get("merge_keys"))
    return ident, mode, keys


# ----------------------------------------------------------------------------------- ingest_sql


def validate_sql(p: dict[str, Any]) -> None:
    _, mode, _ = _check_target(p)
    if not (p.get("connection") or "").strip():
        raise params.ParamError("connection is required")
    params.sql_source(p.get("table"), p.get("query"))
    inc = (p.get("incremental_column") or "").strip()
    if inc:
        params.columns(inc, "incremental_column")
        if mode == "replace":
            raise params.ParamError("incremental_column cannot be combined with mode=replace")
    if not 1 <= int(p.get("chunk_size") or 0) <= 1_000_000:
        raise params.ParamError("chunk_size must be between 1 and 1000000")


def run_sql(ctx: StepContext, secrets: list[str | None]) -> StepOutcome:
    from . import sql

    p = ctx.params
    validate_sql(p)
    ident, mode, keys = _check_target(p)
    conn = _connection(p["connection"], ("postgres", "mysql"))
    secrets.append(conn.secret)
    table, query = params.sql_source(p.get("table"), p.get("query"))
    inc = (p.get("incremental_column") or "").strip() or None
    wm = bronze.read_watermark(ctx.catalog, ident, inc) if inc else None
    uri = sql.source_uri(conn, table, query)
    ctx.log(f"Extracting from {uri} (incremental_column={inc}, watermark={wm})")
    chunks = sql.extract(
        conn, table=table, query=query, incremental_column=inc, watermark=wm, chunk_size=p["chunk_size"]
    )
    data = arrow.concat(chunks)
    ctx.log(f"Extracted {data.num_rows} rows in {len(chunks)} chunk(s)")
    new_wm = bronze.max_value(data, inc) if inc and data.num_rows else None
    res = bronze.write(ctx, ident, data, mode=mode, merge_keys=keys, source_uri=uri)
    if inc and new_wm is not None:
        bronze.save_watermark(ctx.catalog, ident, inc, new_wm)
        ctx.log(f"Watermark {inc} advanced to {new_wm}")
    return StepOutcome(rows_in=data.num_rows, rows_out=res.rows, snapshot_id=res.snapshot_id, message=res.message)


ingest_sql = ConnectorPipeline(
    name="ingest_sql",
    title="Ingest: SQL database → Bronze",
    description="Copies a PostgreSQL/MySQL table or SELECT query into a Bronze Iceberg table "
    "(append, replace or merge on keys; optional incremental watermark column).",
    domain="connectors",
    params=[
        Param("connection", "string", None, "Name of a postgres or mysql connection"),
        Param("table", "string", None, "Source table (<table> or <schema>.<table>); or use query"),
        Param("query", "string", None, "SELECT statement to run instead of a table"),
        *_target_params(),
        Param("incremental_column", "string", None, "Only rows with a greater value than the last run's maximum"),
        Param("chunk_size", "integer", 50_000, "Rows per extraction chunk"),
    ],
    steps=[
        Step(
            "extract_load",
            "Extract rows with dlt's sql_database source and write them to Bronze",
            _guarded(run_sql),
            inputs=["{connection}"],
            outputs=["{target_namespace}.{target_table}"],
        )
    ],
    validator=validate_sql,
)


# ----------------------------------------------------------------------------------- ingest_changes


def validate_changes(p: dict[str, Any]) -> None:
    params.target(p.get("target_namespace"), p.get("target_table"))
    if not (p.get("connection") or "").strip():
        raise params.ParamError("connection is required")
    if not (p.get("table") or "").strip():
        raise params.ParamError("table is required")
    params.sql_source(p["table"], None)
    if not params.IDENT.match(p.get("publication") or ""):
        raise params.ParamError(f"publication must match {params.IDENT.pattern}")
    if not 1 <= int(p.get("chunk_size") or 0) <= 1_000_000:
        raise params.ParamError("chunk_size must be between 1 and 1000000")


def run_changes(ctx: StepContext, secrets: list[str | None]) -> StepOutcome:
    from . import changes

    p = ctx.params
    validate_changes(p)
    ident = params.target(p["target_namespace"], p["target_table"])
    conn = _connection(p["connection"], ("postgres",))
    secrets.append(conn.secret)
    return changes.follow(ctx, conn, ident, p["table"].strip(), p["publication"])


ingest_changes = ConnectorPipeline(
    name="ingest_changes",
    title="Ingest: changes of a PostgreSQL table → Bronze",
    description="Keeps a Bronze table equal to a PostgreSQL table: the first run copies it, and each later run "
    "brings in only the rows that were added, changed or deleted since, from the database's own log. Give it a "
    "schedule to keep up.",
    domain="connectors",
    params=[
        Param("connection", "string", None, "Name of a postgres connection"),
        Param("table", "string", None, "Source table with a primary key (<table> or <schema>.<table>)"),
        Param("publication", "string", "openlakehouse", "Publication in the database that has this table"),
        *_target_params()[:2],
        Param("stop", "boolean", False, "Stop following: the database may forget the changes, the table stays"),
        Param("chunk_size", "integer", 50_000, "Rows per extraction chunk"),
    ],
    steps=[
        Step(
            "follow",
            "Read the changed keys from the log, and put the rows as they are now in Bronze",
            _guarded(run_changes),
            inputs=["{connection}"],
            outputs=["{target_namespace}.{target_table}"],
        )
    ],
    validator=validate_changes,
)


# ----------------------------------------------------------------------------------- ingest_rest


def validate_rest(p: dict[str, Any]) -> None:
    _check_target(p)
    has_conn, base = bool((p.get("connection") or "").strip()), (p.get("base_url") or "").strip()
    if has_conn == bool(base):
        raise params.ParamError("set exactly one of connection or base_url")
    if base:
        params.http_url(base, "base_url")
    params.json_object(p.get("query_params"), "query_params")
    params.paginator_options(p.get("paginator"), p.get("paginator_options"))
    if not 1 <= int(p.get("max_pages") or 0) <= 100_000:
        raise params.ParamError("max_pages must be between 1 and 100000")


def run_rest(ctx: StepContext, secrets: list[str | None]) -> StepOutcome:
    from . import rest

    p = ctx.params
    validate_rest(p)
    ident, mode, keys = _check_target(p)
    conn = _connection(p["connection"], ("http",)) if p.get("connection") else None
    if conn is not None:
        secrets.append(conn.secret)
    base_url = conn.config["base_url"] if conn else p["base_url"]
    headers = dict(conn.config.get("headers", {})) if conn else {}
    style, opts = params.paginator_options(p.get("paginator"), p.get("paginator_options"))
    path = p.get("path") or ""
    cfg = rest.rest_config(
        base_url,
        path,
        headers=headers,
        auth=rest.auth_for(conn),
        params=params.json_object(p.get("query_params"), "query_params"),
        records=(p.get("records") or "").strip() or None,
        paginator=rest.paginator_for(style, opts),
    )
    uri = rest.source_uri(base_url, path)
    ctx.log(f"Requesting {uri} (paginator={style}, max_pages={p['max_pages']})")
    rows = rest.extract(cfg, p["max_pages"])
    data = arrow.sanitize(arrow.records_to_arrow(rows)) if rows else pa.table({})
    ctx.log(f"Extracted {data.num_rows} records with {data.num_columns} columns")
    res = bronze.write(ctx, ident, data, mode=mode, merge_keys=keys, source_uri=uri)
    return StepOutcome(rows_in=data.num_rows, rows_out=res.rows, snapshot_id=res.snapshot_id, message=res.message)


ingest_rest = ConnectorPipeline(
    name="ingest_rest",
    title="Ingest: REST API → Bronze",
    description="Pages through a JSON REST endpoint (page number, offset, cursor, Link header or JSON "
    "next-link pagination) and writes the records to a Bronze Iceberg table.",
    domain="connectors",
    params=[
        Param("connection", "string", None, "Name of an http connection (base URL, headers, auth)"),
        Param("base_url", "string", None, "Base URL for unauthenticated APIs (instead of a connection)"),
        Param("path", "string", "", "Endpoint path relative to the base URL"),
        Param("query_params", "string", None, 'Extra query parameters as a JSON object, e.g. {"per_page": 100}'),
        Param("records", "string", None, "JSONPath to the record list in each response (default: auto-detect)"),
        Param("paginator", "string", "auto", "auto | none | page_number | offset | cursor | link_header | json_link"),
        Param("paginator_options", "string", None, 'Paginator options as a JSON object, e.g. {"cursor_path": "next"}'),
        Param("max_pages", "integer", 10_000, "Safety limit on the number of pages requested"),
        *_target_params(),
    ],
    steps=[
        Step(
            "extract_load",
            "Request all pages with dlt's rest_api source and write the records to Bronze",
            _guarded(run_rest),
            inputs=["{connection}"],
            outputs=["{target_namespace}.{target_table}"],
        )
    ],
    validator=validate_rest,
)


# ----------------------------------------------------------------------------------- ingest_file


def validate_file(p: dict[str, Any]) -> None:
    _check_target(p)
    kind, src = params.file_source(p.get("source"))
    params.file_format(p.get("format"), src)
    if kind == "s3" and not (p.get("connection") or "").strip():
        raise params.ParamError("s3:// sources need an s3 connection")
    if kind == "landing":
        if (p.get("connection") or "").strip():
            raise params.ParamError("landing/ paths are read with platform credentials; remove connection")
        from openlakehouse.landing import LandingPathError, landing_key

        try:
            landing_key(src, allow_glob=True)
        except LandingPathError as e:
            raise params.ParamError(str(e)) from None
    if params.file_format(p.get("format"), src) == "document" and p.get("mode") == "merge":
        raise params.ParamError("documents need no merge: with append, a document that is loaded again is replaced")
    if p.get("searchable"):
        if params.file_format(p.get("format"), src) != "document":
            raise params.ParamError("searchable is for documents; for other tables, use AI columns on the table's page")
        if not llm.embedding_configured():
            raise params.ParamError("searchable needs the local model (./olh assistant enable)")
    delim = p.get("csv_delimiter") or ","
    if len(delim) != 1:
        raise params.ParamError("csv_delimiter must be a single character")


class _With:
    """The context of a run with other parameters, to call another pipeline's step from this one."""

    def __init__(self, ctx: StepContext, given: dict[str, Any]) -> None:
        self._ctx, self.params = ctx, given

    def __getattr__(self, name: str) -> Any:
        return getattr(self._ctx, name)


def _make_searchable(ctx: StepContext, ident: str) -> int:
    """Vectors for the passages that are new or changed (ADR-0099)."""
    given = {"source": ident, "key": "passage_id", "columns": "text", "task": "embed", "max_rows": 10_000}
    done = 0
    while True:
        rows = ai_columns.run(_With(ctx, ai_columns.pipeline.resolve_params(given))).rows_out or 0
        done += rows
        if rows < given["max_rows"]:
            return done


def run_file(ctx: StepContext, secrets: list[str | None]) -> StepOutcome:
    from openlakehouse.landing import landing_key, platform_s3

    from . import files

    p = ctx.params
    validate_file(p)
    ident, mode, keys = _check_target(p)
    kind, src = params.file_source(p["source"])
    fmt = params.file_format(p.get("format"), src)
    delim = p.get("csv_delimiter") or ","
    s = get_settings()
    known = _versions(ctx, ident) if fmt == "document" and mode == "append" else {}
    docs = files.Documents(known, ctx.log)
    tables: list[pa.Table] = []
    paths: list[str] = []
    if kind == "landing":
        key = landing_key(src, allow_glob=True)
        uri = f"s3://{key}"
        if fmt == "document":
            files.read_documents(platform_s3(), key, s.landing_max_bytes, docs)
        else:
            tables, paths = files.read_from_fs(platform_s3(), key, fmt, delim)
    elif kind == "s3":
        conn = _connection(p.get("connection"), ("s3",))
        secrets.append(conn.secret)
        files.check_s3_bucket(conn, src)
        uri = conn.public_uri(files.s3_path(src).split("/", 1)[1])
        if fmt == "document":
            files.read_documents(conn.s3_filesystem(), files.s3_path(src), s.landing_max_bytes, docs)
        else:
            tables, paths = files.read_from_fs(conn.s3_filesystem(), files.s3_path(src), fmt, delim)
    else:
        conn = _connection(p["connection"], ("http",)) if p.get("connection") else None
        if conn is not None:
            secrets.append(conn.secret)
        uri = files.source_uri_http(src)
        if fmt == "document":
            files.read_http_document(src, conn, s.landing_max_bytes, docs)
        else:
            tables, paths = files.read_http(src, conn, fmt, delim, s.connector_max_download_bytes), [uri]
    if fmt == "document":
        return _write_documents(ctx, ident, mode, uri, docs)
    data = arrow.concat(tables)
    ctx.log(f"Read {data.num_rows} rows from {len(paths)} {fmt} file(s) at {uri}")
    res = bronze.write(ctx, ident, data, mode=mode, merge_keys=keys, source_uri=uri)
    return StepOutcome(rows_in=data.num_rows, rows_out=res.rows, snapshot_id=res.snapshot_id, message=res.message)


def _versions(ctx: StepContext, ident: str) -> dict[str, str]:
    """The version of each document in the table, to leave out those that did not change."""
    from pyiceberg.exceptions import NoSuchTableError

    try:
        tbl = ctx.catalog.load_table(ident)
    except NoSuchTableError:
        return {}
    if not {"file", "_file_version"} <= {f.name for f in tbl.schema().fields}:
        return {}
    rows = tbl.scan(selected_fields=("file", "_file_version")).to_arrow()
    return dict(zip(rows["file"].to_pylist(), rows["_file_version"].to_pylist(), strict=True))


def _write_documents(ctx: StepContext, ident: str, mode: str, uri: str, docs: Any) -> StepOutcome:
    read, same, failed = docs.read, docs.same, docs.failed
    for name, reason in failed:
        ctx.log(f"Skipped {name}: {reason}", "WARN")
    if failed and not read and not same:
        raise params.ParamError(f"no document could be read. {failed[0][0]}: {failed[0][1]}")
    ctx.log(f"Read {len(read)} document(s) at {uri}; {len(same)} did not change since the last load")
    found = len(read) + len(same)
    ctx.quality(ident, "documents that could be read", not failed, found, found + len(failed), True)
    done, notes, snapshot = 0, [], None
    if read:
        data = arrow.concat(docs.tables)
        res = bronze.write(ctx, ident, data, mode=mode, merge_keys=[], source_uri=uri, instead_of=("file", read))
        done, snapshot = res.rows, res.snapshot_id
        notes.append(res.message)
    if same:
        notes.append(f"{len(same)} document(s) unchanged")
    if failed:
        notes.append(f"{len(failed)} document(s) skipped, see the log")
    if ctx.params.get("searchable"):
        notes.append(f"{_make_searchable(ctx, ident)} passages made searchable")
    return StepOutcome(rows_in=done, rows_out=done, snapshot_id=snapshot, message=", ".join(notes))


ingest_file = ConnectorPipeline(
    name="ingest_file",
    title="Ingest: files → Bronze",
    description="Loads CSV, JSON, JSONL or Parquet files from the landing zone (landing/...), an S3 "
    "connection or an HTTP URL into a Bronze Iceberg table. File names may use * in the last segment. Documents "
    "(PDF, Word, PowerPoint, HTML, Markdown, text) become one row per passage, with the file and the page.",
    domain="connectors",
    params=[
        Param("source", "string", None, "landing/<path>, s3://<bucket>/<key> or http(s)://<url>"),
        Param("connection", "string", None, "s3 connection (s3:// sources) or http connection (optional)"),
        Param("format", "string", "auto", "auto | csv | json | jsonl | parquet | document"),
        Param("csv_delimiter", "string", ",", "CSV field delimiter"),
        Param("searchable", "boolean", False, "Documents: let people and the assistant find passages by meaning"),
        *_target_params(),
    ],
    steps=[
        Step(
            "extract_load",
            "Read the file(s) with PyArrow and write them to Bronze",
            _guarded(run_file),
            inputs=["{source}"],
            outputs=["{target_namespace}.{target_table}"],
        )
    ],
    validator=validate_file,
)
