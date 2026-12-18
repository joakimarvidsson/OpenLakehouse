# 0006. FastAPI control plane and React/TypeScript UI

- Status: Accepted
- Date: 2026-10-11

## Context
An integrated lakehouse experience comes from a unified control plane: workspace, catalog browser, SQL editor, jobs, models, and admin. It glues together the Polaris, Dagster, MLflow, Trino, Keycloak and RustFS APIs. Most of the ecosystem's SDKs are Python: pyiceberg, duckdb, dagster, mlflow, trino, dlt.

## Decision
- **Backend:** Python 3.12+ with **FastAPI 0.143.0** (MIT), Pydantic v2 and an async HTTP client. It calls upstream services through their public APIs only, keeps its state in its own Postgres schema, and authenticates with Keycloak OIDC (bearer JWT validation and role mapping).
- **Frontend:** **React 19.3.0 + TypeScript + Vite 8.3.4** (all MIT), as an SPA served by the API or by nginx. It reaches the API through an OpenAPI-generated TS client.
- Upstream UIs (Superset, Dagster, MLflow, JupyterHub/Marimo, Grafana) are **linked or embedded behind SSO**, not re-implemented in v1.

## Consequences
- One language across the control plane and the data SDKs. OpenAPI gives us typed clients.
- We must harden SSO across several upstream UIs (cookie domains, reverse proxy). A single reverse proxy (Caddy or Traefik, both Apache-2.0/MIT, **unverified** current versions) is needed.
- All code stays permissive (Apache-2.0 core, see licensing.md).

## Alternatives
- Go or Rust backend: better footprint, but it duplicates the Python SDK ecosystem.
- Django: heavier, and its sync-first model fits API aggregation less well.
- Extend Superset or JupyterHub as the shell: this couples us to one upstream's release cycle and UI framework.
