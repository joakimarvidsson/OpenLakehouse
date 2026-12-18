# 0002. Apache Iceberg as the table format

- Status: Accepted
- Date: 2026-10-11

## Context
We need one open table format that every engine we ship (DuckDB, Trino, Spark, and optionally Flink, Doris and StarRocks) can **read and write** through a vendor-neutral catalog API. Evidence is in [component-matrix §1](../research/component-matrix.md#1-table-format-and-libraries).

## Decision
- **Apache Iceberg** (Java 1.12.0, pyiceberg 0.12.0, Apache-2.0) is the only managed table format.
- **Default `format-version = 2`.** Trino 483 marks v3 as *experimental*, with no UPDATE, DELETE or OPTIMIZE on v3. We will move to v3 when Trino and Spark both support v3 row-level operations.
- **Default `write.delete.mode`, `write.update.mode` and `write.merge.mode` to `merge-on-read`.** DuckDB's Iceberg writer supports positional deletes only, and its UPDATE and DELETE *fail* on tables configured for copy-on-write.
- Parquet with zstd as the data file format.
- The Spark runtime is pinned to **Spark 4.1.x + `iceberg-spark-runtime-4.1_2.13:1.12.0`**. There is no Spark 4.2 runtime yet.

## Consequences
- The Iceberg REST spec is the integration contract for every engine (see ADR-0003).
- Merge-on-read accumulates delete files, so we must run compaction and snapshot expiry. Spark `rewrite_data_files` and `expire_snapshots` will run as Dagster jobs, and Amoro is a later option.
- The control plane enforces the default table properties on create.

## Alternatives
- **Delta Lake** (4.4.1, Apache-2.0): strong in the Spark ecosystem, but REST-catalog interoperability across DuckDB and Trino is weaker, and Unity OSS is Delta-first. Rejected as the primary format.
- **Apache Hudi / Paimon**: smaller multi-engine footprint for our engines. Rejected.
- **DuckLake**: elegant, but DuckDB-centric. Deferred; it can be bridged from Iceberg with `iceberg_to_ducklake`.
