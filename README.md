# OpenLakehouse

A self-hosted, fully open-source data and AI platform: an Apache Iceberg lakehouse on
S3-compatible storage with an Apache Polaris catalog, SQL analytics, pipelines and governance in
one unified workspace. No SaaS accounts, no telemetry, no proprietary dependencies.

> **Status: early development (pre-0.1).** The first vertical slice works and is tested end to end:
> RustFS → Polaris → Iceberg → DuckDB → API → unified UI → Bronze/Silver/Gold pipeline.
> Marimo notebooks, scheduling/orchestration, Trino/Spark (full profile), ML with MLflow, dashboards, API tokens,
> TLS, encrypted backups and a read-only [MCP server](docs/mcp.md) for AI assistants are in place; SSO and the
> in-workspace assistant are on the [roadmap](ROADMAP.md) and are shown as *not available yet* in the UI. See the honest
> [capability matrix](docs/parity-matrix.md) and [acceptance gates](ACCEPTANCE.md).

## Quick start (Linux or macOS with Docker)

Requirements: Docker Engine 24+ with Compose v2, ~6 GB free RAM, Python 3.12+ (only for `./olh init`).

```bash
git clone <this repo> openlakehouse && cd openlakehouse
./olh init     # writes .env with random secrets and prints the admin password
./olh up       # builds images, starts everything, waits until healthy
```

| URL | What |
|---|---|
| http://127.0.0.1:8080 | Unified workspace (sign in as `admin` with the printed password) |
| http://127.0.0.1:8082/notebooks/ | Marimo notebook editor (open notebooks from the **Notebooks** page) |
| http://127.0.0.1:8000/api/docs | REST API (OpenAPI / Swagger UI) |
| http://127.0.0.1:8181/api/catalog | Polaris Iceberg REST catalog |
| http://127.0.0.1:9000, :9001 | RustFS S3 API and console |

Then open **Pipelines → Markets: Bronze → Silver → Gold → Run**, and query the result in the
**SQL editor**:

```sql
SELECT symbol, trade_date, close, ret_1d, vol_20d, ret_1d_xs_rank
FROM lakehouse.gld_markets.fct_daily_features
ORDER BY trade_date DESC, ret_1d_xs_rank DESC
LIMIT 20;
```

Everything binds to `127.0.0.1` by default. Do not expose the ports to a network without a TLS
reverse proxy (see `docs/operations.md`).

## Operations

```bash
./olh status              # service health
./olh logs api            # follow logs
./olh down                # stop (data is kept in Docker volumes)
./olh backup              # → backups/olh-<timestamp>.tar.gz (back up .env separately: it holds the secrets)
scripts/restore.sh backups/olh-<ts>.tar.gz --name olh-restore   # restore into an isolated stack
./olh destroy             # delete everything (asks for confirmation)
```

More in [docs/operations.md](docs/operations.md).

## Development and tests

```bash
uv sync                                  # Python workspace + dev tools (uv 0.11)
uv run pytest apps domains packages -q            # unit tests
cd apps/web && npm ci && npm test        # web unit tests
./olh up && scripts/test-e2e.sh          # end-to-end + security tests against the running stack
scripts/acceptance.sh                    # full acceptance from scratch: deploy, e2e, browser, restart,
                                         # backup, isolated restore (uses separate 'olh-acc' projects)
```

## Architecture

See [ARCHITECTURE.md](ARCHITECTURE.md), the [ADRs](DECISIONS.md) and the
[component research](docs/research/component-matrix.md). In short:

- **Storage**: RustFS (S3 API), Apache Iceberg v2 tables, Parquet/zstd.
- **Catalog**: Apache Polaris 1.8 (Postgres-backed) with role-based grants and
  short-lived, path-scoped credential vending.
- **Engines**: DuckDB 1.5 today; Trino and Spark in the full profile (M3).
- **Control plane**: FastAPI, PostgreSQL, Alembic; pipelines as plugins (`domains/*`).
- **Orchestration**: built-in scheduler (cron, retries, backfills). `./olh up --profile full` runs
  pipelines on Dagster 1.13 and exports OpenLineage to Marquez 0.51 (ADR-0017).
- **UI**: React + TypeScript single workspace.

## Security

Authorisation is enforced by the API, by the Polaris catalog (read-only vs. read-write principals)
and by object storage (vended credentials scoped to a table and to read-only access). These
controls are tested by bypassing the UI (`tests/e2e/test_02_security.py`). Row-level security and
column masking are **not** implemented. Report vulnerabilities per [SECURITY.md](SECURITY.md).

## License

Apache License 2.0. Third-party components keep their own licenses; see
[docs/research/licensing.md](docs/research/licensing.md).
