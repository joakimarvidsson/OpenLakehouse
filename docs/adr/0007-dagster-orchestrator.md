# 0007. Dagster as the orchestrator

- Status: Accepted
- Date: 2026-10-11

## Context
We need scheduling, a dependency graph, backfills, sensors and an API that the control plane can drive. It must model data assets (Iceberg tables, ML models), not only tasks, to give a managed-workflows and declarative-pipelines experience. See [component-matrix §5](../research/component-matrix.md#5-orchestration-transformation-ingestion).

## Decision
**Dagster 1.13.x** (Apache-2.0; 1.13.26 on 2026-10-09) runs as its webserver, its daemon and user-code gRPC servers, on Postgres.
- Assets are Iceberg tables written through DuckDB or pyiceberg (Lite) and Spark (Full).
- It integrates with dlt (ingestion), dbt-core or SQLMesh (transformations), MLflow, and Pandera checks.
- The control plane uses the Dagster GraphQL API for runs and asset status.

## Consequences
- Asset lineage and freshness come for free and complement OpenLineage (ADR-0012).
- Dagster OSS has **no built-in RBAC or SSO**. It must sit behind the reverse proxy with Keycloak (oauth2-proxy), and run-level authorization lives in our control plane.
- Weekly releases mean pinning versions and a monthly bump cadence.

## Alternatives
- **Airflow 3.3.2**: the most widely adopted, with native OpenLineage. But it is heavier (4+ services) and task-centric. It may be offered later as a compatibility profile.
- **Prefect 3.8.8**: lighter, but with weaker asset semantics, and its OSS server auth is limited.
- **Kestra / Argo**: YAML-first or K8s-first. Not a good fit for the Lite profile.
