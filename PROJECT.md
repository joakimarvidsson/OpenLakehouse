# OpenLakehouse — project charter

OpenLakehouse is a self-hosted, fully open-source data and AI platform: an open lakehouse
(Apache Iceberg on S3-compatible storage, Apache Polaris catalog), SQL and Python analytics,
pipelines, ML lifecycle, governance and an AI/MCP layer, delivered as one unified workspace.

## Principles
- Entire core is free/open source (prefer Apache-2.0/MIT/BSD); licenses are verified, not assumed
  (see `docs/research/licensing.md`).
- No mandatory SaaS, telemetry, paid API or vendor account. No dependency on a commercial data platform.
- Open standards first: Iceberg, Parquet, SQL, REST/OpenAPI, OIDC, OpenTelemetry, OpenLineage.
- Reuse established engines; integrate rather than fork.
- Security is enforced by backend services and tested by bypassing the UI.
- Nothing is called "done" without an automated test; gaps are documented honestly.

## Scope
Domain-agnostic core. Financial research (Numerai Classic/Signals/Crypto, markets) ships as
plugins under `domains/`, on openly licensed real data where there is any (ADR-0115, ADR-0116). No real-money actions,
ever, without explicit configuration (see `ACCEPTANCE.md` → financial safety).

## Primary target
Linux workstation (Ubuntu/Pop!_OS 24.04, Docker Compose; reference box: Threadripper 2990WX,
up to 128 GB RAM, RTX 3090). macOS development where dependencies permit. CPU-only must work.

## Planning files
| File | Purpose |
|---|---|
| `ARCHITECTURE.md` | system design, components, data flows, security model |
| `ROADMAP.md` | milestones M0–M8 with deliverables |
| `PROGRESS.md` | what is done, verified evidence, what is next (resume point for agents) |
| `DECISIONS.md` | index of ADRs (`docs/adr/`) |
| `ACCEPTANCE.md` | acceptance gates and their automated tests |
| `AGENTS.md` | instructions for coding agents working in this repo |
| `docs/capability-matrix.md` | Lakehouse capabilities and their honest status |
