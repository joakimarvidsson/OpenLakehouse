# Decisions

Architecture Decision Records live in [`docs/adr/`](docs/adr/) (MADR-lite). Evidence for component
choices: [`docs/research/component-matrix.md`](docs/research/component-matrix.md),
licensing: [`docs/research/licensing.md`](docs/research/licensing.md).

| ADR | Decision | Status |
|---|---|---|
| [0001](docs/adr/0001-record-architecture-decisions.md) | Record decisions as ADRs | Accepted |
| [0002](docs/adr/0002-iceberg-table-format.md) | Apache Iceberg v2, merge-on-read defaults | Accepted |
| [0003](docs/adr/0003-polaris-rest-catalog.md) | Apache Polaris as the Iceberg REST catalog (Lakekeeper fallback) | Accepted |
| [0004](docs/adr/0004-rustfs-default-object-store.md) | RustFS as default S3 store (SeaweedFS fallback; MinIO rejected) | Accepted |
| [0005](docs/adr/0005-duckdb-and-trino-engines.md) | DuckDB (lite) + Trino (full) SQL engines | Accepted |
| [0006](docs/adr/0006-fastapi-control-plane-react-ui.md) | FastAPI control plane + React/TS UI | Accepted |
| [0007](docs/adr/0007-dagster-orchestrator.md) | Dagster OSS orchestrator (full profile) | Accepted |
| [0008](docs/adr/0008-mlflow-tracking-registry.md) | MLflow tracking + registry | Accepted |
| [0009](docs/adr/0009-keycloak-oidc.md) | Keycloak for OIDC | Accepted |
| [0010](docs/adr/0010-compose-profiles-no-k8s.md) | Compose lite/full profiles; no Kubernetes for first deployment | Accepted |
| [0011](docs/adr/0011-data-quality-framework.md) | Pandera default DQ; GX optional; Soda Core 4 rejected (ELv2) | Accepted |
| [0012](docs/adr/0012-lineage-openlineage.md) | OpenLineage contract; Marquez (lite) / OpenMetadata (opt-in) | Accepted |
| [0013](docs/adr/0013-modular-control-plane-and-lite-executor.md) | Modular monolith control plane, in-process lite executor, pipeline plugins | Accepted |
| [0014](docs/adr/0014-catalog-enforced-access-and-vended-credentials.md) | Catalog-enforced access, vended scoped credentials, engine hardening | Accepted |
| [0015](docs/adr/0015-lite-scheduler.md) | Built-in scheduler (cron, retries, backfills); amended by 0017: trigger authority in both profiles | Accepted (amended) |
| [0016](docs/adr/0016-ingestion-connectors.md) | Ingestion connectors: dlt for extraction only, writes through the platform catalog; encrypted connection secrets | Accepted |
| [0017](docs/adr/0017-dagster-executor-full-profile.md) | Full profile: Dagster executes runs (one op per step, shared step loop); control plane stays run of record and trigger authority; OpenLineage HTTP export to Marquez | Accepted |

## Decision log (small decisions not worth an ADR)
- 2026-10-11 Pinned: Polaris 1.8.0, RustFS 1.0.1, Postgres 17.11, pyiceberg 0.12.0 (+pyiceberg-core), DuckDB 1.5.6.
- 2026-10-11 Polaris JDBC persistence needs `?currentSchema=polaris_schema` and a pre-created schema (Polaris ≥1.8).
- 2026-10-11 Polaris root bootstrap credentials are passed via a temp file, not argv (admin tool logs argv).
- 2026-10-11 Image builds accept an optional CA bundle build secret (`OLH_BUILD_CA_BUNDLE`) for TLS-intercepting proxies.
- 2026-10-11 Lineage stored in the control plane DB + OpenLineage events until Marquez lands (M2).
- 2026-10-11 Pinned for the full profile: Dagster 1.13.26 (dagster-webserver/-graphql 1.13.26, dagster-postgres 0.29.26) and Marquez 0.51.1 (API + web; newest published image as of 2026-10-11, released 2025-03-27 — release cadence still stalled, see ADR-0012).
- 2026-10-11 Dagster instance storage uses `postgresql+psycopg2`: SQLAlchemy 2.1 maps `postgresql://` to psycopg 3, which dagster-postgres 0.29 does not handle ("the connection is closed").
- 2026-10-11 Marquez runs with our own config (no OpenSearch, credentials from env, no request log) instead of the image's dev config.
- 2026-10-11 Data quality in M1 uses built-in checks recorded per run; Pandera arrives with M2.
