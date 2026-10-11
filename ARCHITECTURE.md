# Architecture

## Current deployment (lite profile, M1)

```mermaid
flowchart LR
  user([Browser]) -->|HTTP :8080| web[web<br/>nginx + React SPA]
  agent([SDK / scripts / tests]) -->|REST :8000| api
  web -->|/api proxy| api[api<br/>FastAPI control plane]
  api -->|SQLAlchemy| pg[(postgres 17<br/>openlakehouse db)]
  api -->|Iceberg REST + OAuth2| polaris[Apache Polaris 1.8<br/>Iceberg REST catalog]
  api -->|DuckDB iceberg ext / PyIceberg| polaris
  api -->|S3 with vended STS creds| rustfs[(RustFS 1.0<br/>S3 object storage)]
  polaris -->|JDBC| pgp[(postgres<br/>polaris db)]
  polaris -->|STS AssumeRole, metadata files| rustfs
```

| Service | Image | Port (host, 127.0.0.1) | Purpose |
|---|---|---|---|
| web | `openlakehouse/web` (nginx-unprivileged) | 8080 | Unified workspace UI; proxies `/api` |
| api | `openlakehouse/api` (python 3.13 slim) | 8000 | Control plane: auth, RBAC, catalog, SQL, pipelines, audit |
| polaris | `apache/polaris:1.8.0` | 8181 | Iceberg REST catalog, RBAC, credential vending |
| polaris-bootstrap | `apache/polaris-admin-tool:1.8.0` | – | One-shot realm/root bootstrap (idempotent) |
| rustfs | `rustfs/rustfs:1.0.1` | 9000 (S3), 9001 (console) | Object storage for the warehouse bucket |
| postgres | `postgres:17.11-alpine` | – (internal) | Metadata: `openlakehouse` (control plane), `polaris` (catalog) |

All ports bind to `127.0.0.1` by default (`OLH_BIND`). Remote access must go through a TLS
reverse proxy (documented in M6); services speak plain HTTP on the internal network.

## Control plane modules (`apps/api/src/openlakehouse`)
- `config` – settings from `OLH_*` env vars.
- `db` + `migrations/` – SQLAlchemy models and Alembic migrations (applied at startup).
- `security` – argon2id passwords, HS256 JWT sessions, role hierarchy, audit log, Fernet secret encryption.
- `lakehouse.polaris` – Polaris management client; idempotent bootstrap of bucket, catalog, roles,
  grants and service principals; credential rotation.
- `lakehouse.catalog` – PyIceberg REST catalogs per access level; table metadata.
- `lakehouse.query` – DuckDB engines attached to Polaris, SQL guard, cancellation/timeouts.
- `lakehouse.tables` – table creation with default properties (ADR-0002), schema evolution helpers.
- `pipelines.base` – plugin contract (Pipeline, Step, Param, StepContext).
- `pipelines.runner` – persisted in-process executor, quality + lineage + OpenLineage recording.
- `routers/*` – REST API (`/api/openapi.json`).
- `ops.objects` – S3 object backup/restore.

Domain plugins (`domains/*`) register pipelines via the `openlakehouse.pipelines` entry point.

- `connections` + `routers/connections` – registry of external sources (postgres/mysql/http/s3) with
  write-only, Fernet-encrypted secrets and redaction helpers (ADR-0016).
- `landing` + `routers/files` – engineer-only uploads to `s3://<bucket>/landing/` for file ingestion.

Ingestion connectors (`packages/connectors`, ADR-0016) register `ingest_sql`, `ingest_rest` and
`ingest_file`: dlt sources extract in-process (no dlt destination/state), and Bronze writes go through
the writer catalog principal with `_source/_batch_id/_ingested_at`, additive schema evolution and
drift warnings. E2E sources are synthetic: a demo database on the platform Postgres and the
`synthetic-api` fixture (`infra/compose/docker-compose.test.yml`, test runs only).

## Lakehouse layout
- Catalog `lakehouse` (Polaris, INTERNAL) at `s3://lakehouse/warehouse/lakehouse`.
- Namespaces by layer prefix: `brz_*` (raw, append-only), `slv_*` (validated/conformed),
  `gld_*` (curated features/marts), `plt_*` (platform), `sbx_*` (sandbox).
- Tables are Iceberg v2, Parquet/zstd, merge-on-read defaults. Naming: `dim_*`, `fct_*`, `ref_*`, `brg_*` in Gold.

### Markets medallion pipeline (reference)
`synthetic://markets/ohlcv` → `brz_markets.ohlcv_raw` (append, ingestion metadata) →
`slv_markets.ohlcv_daily` (typed, validated, de-duplicated, upsert on `(symbol, trade_date)`,
partitioned by month; invalid rows → `slv_markets.ohlcv_rejects`; watermark in table properties) →
`gld_markets.fct_daily_features` + `gld_markets.dim_symbol` (rebuilt from Silver).

## Security model
See ADR-0014. Summary: API RBAC → per-access-level Polaris principals → vended, path-scoped,
short-lived S3 credentials → hardened DuckDB. Every denial is written to the audit log.
Not yet implemented: OIDC/SSO (M6), per-user catalog principals, namespace-level grants,
row filters/column masks (unsupported), TLS termination (M6).

## Environments
`OLH_ENVIRONMENT` (dev/test/prod) is reserved for per-environment catalogs and bucket prefixes
(M2). Today isolation between environments is achieved by separate compose projects
(`OLH_PROJECT`, `OLH_NETWORK`, ports) — the restore test uses this.

## Planned additions (full profile)
Trino 483 and Spark 4.1 (M3), Dagster (M2), MLflow (M4), Marquez/OpenLineage (M2),
Keycloak (M6), Prometheus/OTel/Grafana (M6), Ollama + MCP server (M7). See ROADMAP.md.
