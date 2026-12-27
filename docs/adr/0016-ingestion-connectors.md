# ADR-0016: Ingestion connectors — dlt for extraction only, writes through our catalog

- Status: Accepted
- Date: 2026-10-11

## Context
M2 needs connectors that land external data (SQL databases, REST APIs, files) in Bronze. The
component matrix adopted dlt (Apache-2.0) as the ingestion SDK. dlt is normally used as a complete
pipeline: sources → normalizer → a *destination* (it has an Iceberg destination through pyiceberg),
with its own state, schema and load packages on disk.

Our platform already owns the things a dlt pipeline would duplicate: runs, logs, retries, schedules,
backfills (ADR-0013/0015), lineage and quality results, and — more importantly — access control.
Every table write must go through Polaris with the platform's writer principal so the catalog
enforces it (ADR-0014). Connection secrets need one place, one encryption scheme and one redaction
policy.

## Decision
1. **dlt is the extraction layer only** (`dlt[sql-database]==1.31.0`). The connector plugins
   (`packages/connectors`, entry points `ingest_sql`, `ingest_rest`, `ingest_file`) build dlt
   *sources* — `sql_table` (pyarrow backend; `query_adapter_callback` for incremental filters and raw
   SELECTs) and `rest_api_source` (paginators, data selectors, auth classes) — and iterate the
   resources in-process. No `dlt.pipeline()`, no destination, no dlt state or load packages.
   Telemetry is off (`RUNTIME__DLTHUB_TELEMETRY=false`, also set in the API image) and dlt logs at
   WARNING (its request logs can contain query strings).
2. **Writes go through PyIceberg with `ctx.catalog`** (the writer principal, vended credentials) via
   `ensure_table`/`conform`. Targets must be Bronze (`brz_*`). Each row gets `_source`, `_batch_id`
   (run id) and `_ingested_at`. Modes: `append`, `replace` (overwrite) and `merge` (PyIceberg upsert
   on `merge_keys`, NULL keys dropped and duplicate keys in a batch collapsed to the last row, both
   recorded as warn-only checks).
3. **Schema**: inferred from Arrow and sanitised for Iceberg (nested objects flattened to
   `parent__child`, lists to JSON text, unsigned/ns types widened). Later batches may only *add*
   columns; a drift result (`+new`, `-absent`) is recorded as a warn-only quality check on every run.
4. **Incremental SQL** keeps the watermark as Iceberg table properties
   (`olh.watermark.<column>` + `.type`), like the markets Silver table, and filters with
   `column > watermark` in the source query.
5. **Files** are read with PyArrow readers (CSV, JSON, JSONL, Parquet) from the landing zone
   (`s3://<bucket>/landing/`, filled by an engineer-only upload API with size limit and file-name
   sanitising), from an `s3` connection, or over HTTP(S) with a download cap. dlt's filesystem source
   was not used because it would add `s3fs`/`aiobotocore` for capabilities PyArrow already provides.
6. **Connections registry** (`connections` table, `/api/connections`): kinds `postgres`, `mysql`,
   `http`, `s3`. Non-secret settings live in a validated `config` (credentials in URLs or
   credential-like header names are rejected); the single secret is Fernet-encrypted with the key
   used for service credentials and is write-only (`has_secret` in responses). Pipelines reference
   connections by name, so params, schedules, logs and audit never contain secrets. Every connector
   error is redacted (known secret in raw and URL-encoded form, URL userinfo) and re-raised without
   its exception chain before the runner logs it. Postgres sessions are opened read-only.
7. Lineage sources are credential-free URIs: `postgres://host:port/db/schema.table`,
   `http(s)://host/path`, `s3://bucket/key`.

## Consequences
- Connectors get runs, retries, schedules, backfills, lineage and quality without new machinery,
  and Polaris enforcement applies to them exactly as to every other pipeline.
- We forgo dlt's normaliser (child tables for nested lists), its incremental state and its
  destinations; nested lists stay JSON text in Bronze, to be modelled in Silver.
- Each batch is materialised in memory before the Iceberg commit (one snapshot per run). Fine for
  the lite profile's sizes (millions of rows); streaming writes are future work.
- Incremental `>` semantics: rows that arrive later with a cursor value equal to the watermark are
  missed; use a strictly increasing column (ids, commit timestamps) or merge mode.
- Engineers can make the API connect to any host they can name (inherent to connectors, incl. internal
  hostnames). An egress allow-list is future work (M6 hardening); connections are audited.
- MySQL has no session-level read-only guard yet: use a read-only database user.
- Streaming (Kafka) remains planned. Changes of a PostgreSQL table are followed since ADR-0200.

## Alternatives
- **dlt pipeline with its Iceberg/filesystem destination**: rejected — writes would bypass the
  platform's catalog principal and run bookkeeping, and add a second state store.
- **Airbyte**: rejected for the lite profile (many containers, heavy; connectors as Docker images).
- **Hand-written extractors**: rejected — dlt's paginators, auth classes and SQL reflection are
  mature and Apache-2.0.
