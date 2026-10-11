# 0005. DuckDB as the lightweight engine and Trino as the distributed SQL engine

- Status: Accepted
- Date: 2026-10-11

## Context
The Lite profile must run on a laptop or small VM (≤ 8 GB RAM). The Full profile needs concurrent, multi-user SQL for BI. Spark remains for heavy batch and ML (Full only). See [component-matrix §4](../research/component-matrix.md#4-query-engines).

## Decision
- **DuckDB 1.5.6** with the `iceberg` extension is the default engine. It is embedded in the control plane (query API, previews), in Marimo, and in Dagster assets. It connects to Polaris with `ATTACH '<warehouse>' AS lake (TYPE ICEBERG, ENDPOINT 'http://polaris:8181/api/catalog', ...)` using OAuth2 client credentials.
- **Trino 483** is the shared SQL endpoint in the Full profile, for Superset, JDBC and BI users. It uses `iceberg.catalog.type=rest`, `iceberg.rest-catalog.security=OAUTH2`, and `nested-namespace-enabled` only if we use nested namespaces (we will not in v1).
- **Spark 4.1.3** with Iceberg 1.12.0 runs in Full for batch, ML feature engineering and table maintenance.

## Consequences
- **Compat matrix to enforce:**
  - Tables use format v2 and merge-on-read (ADR-0002).
  - DuckDB writes are positional deletes only, and target file size is not honoured, so compaction runs in Spark.
  - Trino v3 support is experimental.
  - Spark must stay on 4.1 until an `iceberg-spark-runtime-4.2` ships.
- DuckDB writes need an attached catalog and only support S3, S3 Tables and GCS backends. That is fine with RustFS over S3.
- Two SQL dialects are exposed (DuckDB and Trino). The UI query editor labels which engine is used, and SQLGlot (via SQLMesh) can help transpile.
- Watch item: Trino has not released since 483 (2026-07-18).

## Alternatives
- **StarRocks / Doris**: fast MPP engines with Iceberg REST support, but 4–8 GB minimum and a second "warehouse" mental model. Deferred as an optional Full engine.
- **Spark-only**: too heavy for Lite and poor at interactive BI.
- **Sail / DataFusion**: promising Rust engines. Watch.

## Update (2026-10-11)
Implemented as described in [ADR-0018](0018-trino-and-spark-engines.md): Trino 483 serves HTTPS with password users and two catalogs (reader/writer principals) per Polaris catalog; Spark 4.1.3 + Iceberg 1.12.0 runs as a Spark Connect server and batch job runner.
