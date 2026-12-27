# OpenLakehouse

A self-hosted, fully open-source data and AI platform: an Apache Iceberg lakehouse on
S3-compatible storage with an Apache Polaris catalog, SQL analytics, pipelines and governance in
one unified workspace. No SaaS accounts, no telemetry, no proprietary dependencies.

> **Status: pre-1.0, under active development.** Tested end to end: RustFS → Polaris → Iceberg → DuckDB → API →
> unified UI, Bronze/Silver/Gold pipelines, dbt-style SQL models, cron, table-change and file-arrival triggers, marimo notebooks,
> Trino/Spark and Dagster (full profile), ML with MLflow, dashboards, API tokens, TLS, encrypted backups, Prometheus
> metrics, a read-only [MCP server](docs/mcp.md) for AI assistants and an opt-in SQL assistant on a local model.
> SSO is on the [roadmap](ROADMAP.md); planned features are shown as *not available yet* in the UI. See the honest
> [capability matrix](docs/capability-matrix.md), [acceptance gates](ACCEPTANCE.md) and [changelog](CHANGELOG.md).

## Quick start (Linux or macOS with Docker)

Requirements: Docker Engine 24+ with Compose v2, ~6 GB free RAM, Python 3.12+ (only for `./olh init`).

```bash
git clone <this repo> openlakehouse && cd openlakehouse
./olh init     # writes .env with random secrets and prints the admin password
./olh up       # builds images, starts everything, waits until healthy
```

| URL | What |
|---|---|
| https://127.0.0.1:8444 | Unified workspace (sign in as `admin` with the printed password; trust `.tls/<project>/ca.crt`) |
| https://127.0.0.1:8082/notebooks/ | Marimo notebook editor (open notebooks from the **Notebooks** page) |
| https://127.0.0.1:8083/mlflow/ | MLflow (open it from the **Models** page) |
| http://127.0.0.1:8000/api/docs | REST API (OpenAPI / Swagger UI) |
| http://127.0.0.1:8181/api/catalog | Polaris Iceberg REST catalog |

To run a published release instead of building from source, see [docs/releasing.md](docs/releasing.md).

Then open **Pipelines → Weather: Bronze → Silver → Gold → Run**. It loads the real daily weather of 52 US cities from NOAA, which is
in the public domain. Query the result in the **SQL editor**, or open the **Weather overview** template under **Dashboards**:

```sql
SELECT l.city, l.state, round(avg(w.tmean_c), 1) AS mean_c, round(sum(w.precipitation_mm)) AS precipitation_mm
FROM lakehouse.gld_weather.fct_daily_weather w
JOIN lakehouse.gld_weather.dim_location l USING (location_id)
GROUP BY ALL
ORDER BY mean_c DESC;
```

Everything binds to `127.0.0.1` by default. Browser origins are HTTPS with a local CA; see `docs/operations.md`
before exposing anything to a network.

## Operations

```bash
./olh status              # service health
./olh logs api            # follow logs
./olh down                # stop (data is kept in Docker volumes)
./olh backup              # → backups/olh-<timestamp>.tar.gz (back up .env separately: it holds the secrets)
scripts/restore.sh backups/olh-<ts>.tar.gz --name olh-restore   # restore into an isolated stack
./olh destroy             # delete everything (asks for confirmation)
```

More in [docs/operations.md](docs/operations.md); when something breaks, [docs/runbook.md](docs/runbook.md).

## Development and tests

```bash
uv sync                                  # Python workspace + dev tools (uv 0.11)
uv run pytest apps domains packages -q -n auto --dist loadfile            # unit tests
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
- **Engines**: DuckDB 2.0 today; Trino and Spark in the full profile (M3).
- **Control plane**: FastAPI, PostgreSQL, Alembic; pipelines as plugins (`domains/*`).
- **Orchestration**: built-in scheduler (cron, retries, backfills). `./olh up --profile full` runs
  pipelines on Dagster 1.13 and exports OpenLineage to Marquez 0.51 (ADR-0017).
- **UI**: React + TypeScript single workspace.

## Security

Authorisation is enforced by the API, by the Polaris catalog (read-only vs. read-write principals)
and by object storage (vended credentials scoped to a table and to read-only access). These
controls are tested by bypassing the UI (`tests/e2e/test_02_security.py`). Admins can restrict a schema to
engineers and admins. Row-level security and
column masking are **not** implemented. Report vulnerabilities per [SECURITY.md](SECURITY.md).

## Contributing

Contributions are welcome: read [CONTRIBUTING.md](CONTRIBUTING.md) and the [code of conduct](CODE_OF_CONDUCT.md).

## License

Apache License 2.0. Third-party components keep their own licenses; see
[docs/research/licensing.md](docs/research/licensing.md).
