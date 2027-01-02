# OpenLakehouse

A data and AI platform that you run yourself, on one computer or server, and that is open source from end to end. It
keeps your data in open formats (Apache Iceberg and Parquet), has an assistant that runs on an open model on your own
machine, and comes with real public data to start with. No accounts with others, no telemetry, no closed parts.

**Try it locally** with `uv sync --frozen` followed by `uv run --frozen openlakehouse-api evidence-demo`.
Publish six synthetic changes to a temporary Iceberg table. Inspect the query behind the three active accounts,
a denied viewer request and an unanswered question. See [the walkthrough and measured results](docs/evidence.md).

![The hurricanes dashboard: seasons since 1950, the track of Katrina and where hurricanes came ashore](docs/images/dashboard-hurricanes.webp)

*One of the dashboards that come with it. The data is that of the US National Hurricane Center.*

## What you get

- **Real data from the first minute.** 68 pipelines load public data from its original source: companies, banks,
  prices, trade, elections, health, climate, flights, borders and more. Nothing is generated. See
  [the full list](docs/data.md), with a question that each can answer.
- **Bronze, Silver and Gold.** Every source goes through the same three layers, with quality checks, rows set aside
  when they are wrong, schedules, and shared dimension tables for places, dates and names in Gold.
- **An assistant that does the work.** Ask in your own words. It finds the tables, writes and checks the SQL, answers
  with a chart, and says when the data can't answer. It can also draft dashboards, SQL models, notebooks and schedules.
  Changes are proposals that you approve. It runs on a free open model that needs no graphics card
  ([which models](docs/ai-models.md)), or on any server with an OpenAI-compatible interface.
- **A home for your own agents.** A [Model Context Protocol server](docs/mcp.md) gives Claude Code, Cursor, VS Code or
  your own agent the same tools, with your rights and with every call in the audit log.
- **Your own data too.** Load files, documents, web interfaces, PostgreSQL and MySQL, or follow the changes of a
  PostgreSQL table.
- **SQL, notebooks, dashboards and metrics** in one workspace, with lineage, search by meaning, alerts and projects as
  files in Git.
- **Machine learning.** Train, compare, register and watch models with MLflow, ask one a question and see what moved its
  answer, and forecast a series.
- **Control.** Single sign-on, roles and groups, restricted schemas, short-lived access to storage for each table, an
  audit log, and encrypted backups with a tested restore.

| | |
|---|---|
| ![Daily money of the US government](docs/images/dashboard-government-cash.webp) | ![Occupations and the use of AI](docs/images/dashboard-occupations.webp) |
| What the US government takes in and pays out, day by day | Where people use AI in their work, by occupation |

![A question to a model: the chance that a small business loan fails, and what moved the answer](docs/images/ask-a-model.webp)

*A model trained on real small business loans of the USA answers for one case, and says what moved the answer.*

The [capability matrix](docs/capability-matrix.md) says honestly what works, what works in part and what does not. Not
there today: rules for single rows or columns, streaming, and more than one worker machine. The app marks what is planned
as *not available yet*.

## Quick start (Linux or macOS with Docker)

You need Docker Engine 24 or newer with Compose v2, about 6 GB of free memory, and Python 3.12 or newer (only for
`./olh init`). The assistant's smallest model needs about 8 GB more.

```bash
git clone https://github.com/joakimarvidsson/OpenLakehouse.git && cd OpenLakehouse
./olh init               # writes .env with random secrets and prints the admin password
./olh up                 # builds the images, starts everything and waits until it is healthy
./olh assistant enable   # optional: the assistant, with the open model that fits this machine
```

To use the published images instead of building them, see [docs/releasing.md](docs/releasing.md#deploy-a-published-release).

| URL | What |
|---|---|
| https://127.0.0.1:8444 | The workspace (sign in as `admin` with the printed password; trust `.tls/<project>/ca.crt`) |
| https://127.0.0.1:8444/api/mcp | MCP server for AI tools |
| https://127.0.0.1:8082/notebooks/ | Notebooks (open them from the **Notebooks** page) |
| https://127.0.0.1:8083/mlflow/ | MLflow (open it from the **Models** page) |
| http://127.0.0.1:8000/api/docs | REST API |
| http://127.0.0.1:8181/api/catalog | Iceberg REST catalog |

Then load some data: **Load all** on the home page loads every source, or pick one under **Pipelines**. The weather of
52 US cities is a small one to begin with. Open its dashboard, ask the assistant, or query it in the **SQL editor**:

```sql
SELECT l.city, l.state, round(avg(w.tmean_c), 1) AS mean_c, round(sum(w.precipitation_mm)) AS precipitation_mm
FROM lakehouse.gld_weather.fct_daily_weather w
JOIN lakehouse.gld_weather.dim_location l USING (location_id)
GROUP BY ALL
ORDER BY mean_c DESC;
```

Everything binds to `127.0.0.1` by default. Browser origins are HTTPS with a local CA; see
[docs/operations.md](docs/operations.md) before exposing anything to a network.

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

See [ARCHITECTURE.md](ARCHITECTURE.md), the [decisions](DECISIONS.md) and the
[component research](docs/research/component-matrix.md). In short:

- **Storage**: RustFS (S3 interface), Apache Iceberg tables, Parquet.
- **Catalog**: Apache Polaris, with roles and short-lived credentials for each table.
- **Engines**: DuckDB; also Trino and Spark in the full profile (`./olh up --profile full`).
- **Control plane**: FastAPI and PostgreSQL; pipelines are plugins (`domains/*`), so yours can be one too.
- **Orchestration**: a built-in scheduler (cron, table changes, new files, retries, backfills). The full profile runs
  pipelines on Dagster and sends OpenLineage events to Marquez.
- **AI**: Ollama with open models, embeddings for search by meaning, and MLflow.
- **Workspace**: React and TypeScript.

## Security

The API, the Polaris catalog (read-only or read-write principals) and the object storage (credentials for one table)
each enforce access. Tests go around the user interface to check that (`tests/e2e/test_02_security.py`). Admins can
restrict a schema to engineers and admins, and share it with people and groups. Row-level security and column masking
are **not** implemented. Report vulnerabilities as [SECURITY.md](SECURITY.md) says.

## Contributing

Contributions are welcome: read [CONTRIBUTING.md](CONTRIBUTING.md) and the [code of conduct](CODE_OF_CONDUCT.md).

## License

Apache License 2.0. Third-party components keep their own licenses; see
[docs/research/licensing.md](docs/research/licensing.md).
