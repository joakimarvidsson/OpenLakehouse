# 0013. Modular control-plane monolith with an in-process executor for the lite profile

- Status: Accepted
- Date: 2026-10-11

## Context
The master prompt suggests separate `services/{catalog,query,compute,pipelines,ml,ai}` directories.
In M1 those concerns are small, share one database and one security model, and are deployed together.
Separate network services now would add latency, failure modes and duplicated auth code without
any isolation benefit. ADR-0007 selects Dagster as the orchestrator, but the lite profile must stay
light enough for a laptop.

## Decision
- The control plane is one FastAPI process (`apps/api`, package `openlakehouse`) with internal
  modules that mirror the suggested services: `lakehouse.catalog`, `lakehouse.query`,
  `lakehouse.polaris`, `pipelines`, `routers.*`. Modules talk through Python interfaces, not HTTP,
  so any of them can later be extracted behind the same interface.
- Pipelines are plugins (entry-point group `openlakehouse.pipelines`, contract in
  `openlakehouse.pipelines.base`). Domain packages live under `domains/` and depend only on that
  contract. The markets domain is the first plugin.
- The lite profile runs pipelines on an in-process thread pool with persisted run state, logs,
  quality results and lineage. Orphaned runs are failed on startup. The full profile will hand
  execution to Dagster (M2) using the same plugin contract.

## Consequences
- One image, one migration chain (Alembic), one auth path; fast to iterate.
- The API process does data work; heavy pipelines will compete with request handling until the
  Dagster executor lands. Concurrency is bounded (`OLH_MAX_CONCURRENT_RUNS`).
- Extracting a module later is a refactor, not a rewrite, because routers only depend on module APIs.

## Alternatives
- Microservices per concern now: rejected for M1 (operational cost, no isolation win yet).
- Dagster in the lite profile: rejected; adds a webserver, daemon and its own DB for a laptop install.
