# 0010. Lite/Full Docker Compose profiles; no Kubernetes for the first deployment

- Status: Accepted
- Date: 2026-10-11

## Context
The target users are small teams, labs and on-prem departments that want an integrated lakehouse platform on one or a few hosts. Every existing full-stack project we found is K8s-first (Stackable, Ilum, Open Data Hub) or is a tutorial (see [existing-lakehouse-projects](../research/existing-lakehouse-projects.md)).

## Decision
Use a single `compose.yaml` with **profiles**.

| Profile | Services | Target |
|---|---|---|
| `lite` (default) | Postgres 17.11, RustFS, Polaris, Keycloak, control plane API and UI, Dagster (webserver + daemon), Marimo, MLflow, Marquez (optional) | 4 vCPU / 8 GB |
| `full` | lite + Trino, Spark (master + 1 worker + Spark Connect), JupyterHub, Superset (+ Redis), Prometheus, OTel Collector, Grafana (opt-in, AGPL) | 8–16 vCPU / 32 GB |
| add-ons | `ai` (Ollama; `vllm` needs a GPU), `streaming` (Kafka, Debezium), `openmetadata` (source-available notice) | – |

- All images are pinned by exact tag (later by digest). Secrets come from `.env` / Docker secrets.
- Healthchecks and one-shot bootstrap containers handle setup: catalogs, buckets, realms and grants.
- Helm/K8s is explicitly **out of scope for v1**. The service configuration is kept twelve-factor so it can be ported later.

## Consequences
- Lowest barrier to entry, and reproducible on one VM.
- No HA. Scaling is vertical, or uses Trino and Spark workers on extra hosts by hand.
- Backup and restore of Postgres and RustFS must be scripted.
- The resource figures above are estimates and must be measured in CI (**unverified**).
- Update 2026-10-11 (ADR-0013, ADR-0015, ADR-0017): as built, `lite` is Postgres, RustFS, Polaris,
  API and UI (in-process executor + built-in scheduler); Dagster (code server, webserver, daemon) and
  Marquez (API + web) are in `full`. Measured peak container memory: ~1.0 GiB lite components,
  ~2.2 GiB full (see docs/operations.md).

## Alternatives
- K8s and Helm first: better for production HA, but excludes the main target audience. Planned for a later phase.
- Nomad or Swarm: smaller ecosystem.
