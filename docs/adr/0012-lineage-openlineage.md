# 0012. Lineage: OpenLineage as the standard; Marquez (Lite) and OpenMetadata (opt-in Full) as backends

- Status: Accepted
- Date: 2026-10-11

## Context
We want column- and job-level lineage across Spark, Dagster, dbt/SQLMesh, Trino and Polaris, and a catalog UI. See [component-matrix §8](../research/component-matrix.md#8-metadata-lineage-quality).

Candidates:
- **Marquez**: the OpenLineage reference backend. Apache-2.0 and light, but its last image was 0.51.1 on 2025-03-27, so releases have stalled.
- **OpenMetadata 2.0.5**: rich catalog and lineage. The server is Apache-2.0, but the **ingestion framework is under the Collate Community License** (source-available), and it is heavy (OpenSearch, DB, ingestion runner).
- **DataHub 1.7**: Apache-2.0 throughout, but heavy (Kafka, OpenSearch, GMS).

## Decision
1. **OpenLineage (1.53.x, Apache-2.0) is the only lineage contract.**
   - The emitters are the Spark OpenLineage listener, the Dagster sensor/integration, dbt via `openlineage-dbt` (SQLMesh support **unverified**), and the Polaris OpenLineage extension (`polaris-extensions-openlineage` 1.8.0).
   - The control plane emits events for UI-run queries.
   - All events go to one configurable HTTP endpoint (the control plane proxies and fans them out).
2. **Lite:** **Marquez** stores lineage. The control plane renders lineage from the Marquez API inside our UI, and the Marquez web UI is optional.
3. **Full:** **OpenMetadata** is an **opt-in** profile for business catalog, glossary and discovery. It is labelled with its license caveat, and lineage is fed through its OpenLineage connector. It is not enabled by default.
4. If Marquez remains unmaintained by 2027-Q1, or the OpenMetadata license proves unacceptable, revisit with **DataHub** as the Apache-2.0 alternative. Because of the OpenLineage-only contract, switching backends only means re-pointing the endpoint.

## Consequences
- The vendor-neutral contract lets backends be swapped without touching emitters.
- Marquez maintenance risk: we may need to fork or patch it, or replace it with a small lineage store inside our control plane (OpenLineage events stored in Postgres).
- OpenMetadata adds 4–6 GB and a source-available component. It must stay opt-in under the licensing policy.

## Alternatives
- OpenMetadata as the default: rejected because of its footprint and the ingestion license.
- DataHub as the default: rejected because of its footprint (Kafka plus OpenSearch) for Lite.
- Lineage only from Dagster assets: misses Spark and Trino ad-hoc jobs and column lineage.
