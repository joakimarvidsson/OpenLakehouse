# Capability matrix (honest status)

Statuses: **Implemented and tested** · **Partially implemented** · **Planned** · **Unsupported**.
"Implemented and tested" requires an automated test listed in `ACCEPTANCE.md`. Each row is a capability
teams expect from a lakehouse platform. Last reviewed: 2026-12-28 (1.88.0).

| Capability | OpenLakehouse equivalent | Status |
|---|---|---|
| Open table format, ACID commits | Apache Iceberg v2 via Polaris (atomic catalog commits) | Implemented and tested |
| Schema evolution | Add, rename, widen and drop columns with the uses in view, and go back (ADR-0094); not for nested columns | Implemented and tested |
| Time travel | Iceberg snapshots; `AT (VERSION => id)` in SQL; snapshot picker in UI | Implemented and tested |
| Governed catalog: catalogs/schemas/tables | Polaris catalogs per environment (prod, dev, test; ADR-0034) + namespaces (brz/slv/gld/plt/sbx); table promotion between environments | Implemented and tested (environments; no arbitrary user-created catalogs) |
| Governed catalog: grants | Polaris catalog roles; every interactive request runs as the caller's own Polaris principal (ADR-0035) | Partially implemented (per role, for the whole catalog or without restricted schemas, ADR-0086, which can be shared with people and groups, ADR-0110, ADR-0114; no per-table grants) |
| Governed catalog: row filters / column masks | – | Unsupported |
| Credential vending / storage isolation | Polaris STS vending on RustFS, path-scoped, read-only for readers | Implemented and tested |
| Incremental file ingestion | `ingest_file` (landing zone, S3, HTTP), REST API, Postgres and MySQL connectors; file-arrival triggers run one ingest per new landing file | Implemented and tested (polling, no cloud notifications) |
| Change data capture | `ingest_changes` keeps a Bronze table equal to a PostgreSQL table, deletions included, from the database's own log on a schedule (ADR-0200) | Implemented and tested (PostgreSQL only, not streaming) |
| Real public data | More than 60 pipelines from original sources, listed in [data.md](data.md), with dashboards and schedules (ADR-0254) | Implemented and tested |
| Declarative / medallion pipelines | Plugin pipelines with steps, quality checks, quarantine, watermarks; declarative SQL models (`{{ ref() }}`, data tests, incremental) | Partially implemented (no streaming tables) |
| Job scheduling and triggers | Built-in scheduler: cron, table-change and file-arrival triggers, retries, backfills; Dagster executor in the full profile | Implemented and tested |
| Expectations / data quality | Built-in per-run checks, Pandera contracts, SQL model data tests | Implemented and tested |
| Lineage | Pipeline-recorded table lineage + OpenLineage events; column lineage through SQL models (ADR-0095) | Partially implemented |
| Metrics (semantic layer) | Metrics defined once, split by columns of their own table or of others, asked for by name on the Metrics page, on dashboards, by the assistant and over MCP; which groups made one change (ADR-0096, 0103, 0104) | Implemented and tested |
| AI on rows | A local model labels, extracts or writes from text columns into a new table, incrementally (pipeline `ai_columns`, ADR-0098) | Implemented and tested |
| Documents as rows | `ingest_file` turns PDF, Word, PowerPoint, HTML, Markdown and text into passages with file and page; scans and pictures are read by a local model when turned on (ADR-0100, 0101) | Implemented and tested |
| Vector search | Rows found by meaning: local embeddings in an Iceberg table, compared in DuckDB without an index (ADR-0099) | Implemented and tested |
| Alerts | Limits on a metric or its change, checked on a schedule, on the home page and in the menu (ADR-0097); failed runs and alerts are also told by Slack, Mattermost, ntfy, e-mail or webhook, with a link and without data (ADR-0202) | Implemented and tested |
| SQL editor | SQL editor: history, saved queries, export, cancel, autocomplete | Implemented and tested (API); UI covered by browser test |
| SQL warehouses (serverless/distributed) | DuckDB (single node, both profiles); Trino on the same Polaris tables in the full profile, with the same SQL guard (ADR-0018) | Implemented and tested (single-node Trino; no autoscaling) |
| Spark clusters | Spark 4.1 Connect and `./olh spark-submit` on Polaris tables, read-only and writer catalogs (full profile, ADR-0018) | Implemented and tested (single node; no cluster manager) |
| Notebooks | Marimo editor per project behind platform auth; headless runs as the caller (ADR-0019). JupyterLab planned | Implemented (Marimo, M3) |
| Dashboards | Native dashboards: SELECT widgets checked at save and refresh, run with the refreshing user's role, cached (ADR-0020) | Implemented and tested; the assistant drafts dashboards and widgets that you approve |
| MLflow tracking + registry | MLflow 3.19 server and registry behind platform auth (ADR-0022) | Implemented and tested |
| ML runtime (GPU clusters, PyTorch) | `train_tabular` families incl. PyTorch MLP; GPU detection and opt-in CUDA build with GPU reservation on the host (ADR-0040) | Implemented (CPU tested in CI; GPU path not CI-tested) |
| Feature store | Feature views over Iceberg tables, point-in-time training sets, as-of lookup API (ADR-0033); online store for the newest values by key (ADR-0258) | Implemented and tested |
| Yes/no models from text and numbers | `train_tabular` with a boolean target: probabilities, AUC, what the result rests on, a warning about columns that give the answer away (ADR-0173) | Implemented and tested |
| Foundation model for tables | `model_family=tabicl` in `train_tabular`: open weights with a fixed checksum, reads up to 50,000 rows and is not trained (ADR-0177) | Implemented and tested (CPU in CI; GPU path not CI-tested) |
| Automatic choice of the model | `model_family=best` in `train_tabular`: all families compared on later training rows, never on the test rows (ADR-0178) | Implemented and tested |
| Model monitoring | `check_model`: quality on newer rows, moved inputs (population stability index), champion against challenger; results in `gld_ml.model_checks` and on the Models page (ADR-0179) | Implemented and tested |
| Questions to a model | One case with what is known, averaged over real rows for the rest, with what moved the answer; for people, the assistant and MCP clients (ADR-0180) | Implemented and tested |
| Model serving | `/api/ml/models/{name}/predict` on MLflow pyfunc, as the caller (ADR-0036) | Implemented (CPU, in the API process) |
| Data assistant (natural language to SQL) | Conversations on the Assistant page, the home page and in the SQL editor: finds tables, runs read-only SQL as the caller, checks its own answers, drafts models, dashboards, notebooks and schedules for approval; on a local open model (opt-in Ollama) or any OpenAI-compatible endpoint | Implemented and tested |
| MCP / agent access | MCP server, read-only by default, with proposals that a person approves (`/api/mcp`, ADR-0025, docs/mcp.md) | Implemented and tested (M7) |
| SSO (SAML/OIDC), SCIM | OIDC single sign-on (Keycloak tested; groups → roles), SCIM 2.0 users and groups, single logout (RP-initiated and back-channel) (ADR-0032, ADR-0039) | Implemented and tested (no SAML) |
| Audit logs | Control-plane audit log | Implemented and tested |
| Tracing / query profiles | OpenTelemetry spans for requests, queries, pipeline runs and Polaris; opt-in Jaeger (ADR-0038) | Implemented and tested (no per-operator query profile) |
| System tables / monitoring | Health/compute endpoints, `/api/metrics` and bundled Prometheus with alert rules (full profile); Grafana not bundled (AGPL) | Implemented; the Prometheus scrape test runs on the full profile only |
| Git-backed workspace folders | SQL models, dashboards and notebooks of a project as text files, exported to and imported from a Git checkout (ADR-0087) | Partially implemented (no direct connection to a Git host) |
| Multi-cloud managed service, serverless compute, vectorised proprietary engine | – | Unsupported (out of scope for self-hosted OSS) |
