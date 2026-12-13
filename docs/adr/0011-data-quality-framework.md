# 0011. Data quality framework

- Status: Accepted
- Date: 2026-10-11

## Context
We need declarative data checks that run in Dagster against DuckDB, Spark (and Trino) data, and that surface results in the UI. The license must be permissive. See [component-matrix §8](../research/component-matrix.md#8-metadata-lineage-quality).

## Decision
- **Pandera 0.34.x** (MIT) is the default in-pipeline framework. It defines schemas and checks for pandas, Polars and PySpark (and Ibis), runs them as **Dagster asset checks**, and stores the results in the control plane, with optional OpenLineage `DataQualityAssertions` facets.
- **SQL-level tests** live in the transformation tool: dbt-core tests or SQLMesh audits.
- **GX Core 1.24** (Apache-2.0) is an *optional* integration for teams that already use it.

## Consequences
- Lightweight, with no extra service. Checks are code and are versioned with the pipelines.
- There is no hosted DQ UI like GX Cloud or Soda Cloud, so our UI must render check history.
- GX Core's future roadmap under Fivetran stewardship (announced 2026-05-13) is uncertain, which is why it is not the default.

## Alternatives
- **Soda Core 4.x**: **rejected.** It is now Elastic License 2.0 (repo LICENSE), and PyPI says "Proprietary".
- **Great Expectations as the default**: heavy configuration model, and its governance is in flux.
- **OpenMetadata DQ**: tied to OpenMetadata and the Collate-licensed ingestion framework.
- **dbt tests only**: SQL-only, and they miss Python/ML datasets.
