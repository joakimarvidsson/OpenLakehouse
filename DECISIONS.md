# Decisions

Architecture Decision Records live in [`docs/adr/`](docs/adr/) (MADR-lite). Evidence for component
choices: [`docs/research/component-matrix.md`](docs/research/component-matrix.md),
licensing: [`docs/research/licensing.md`](docs/research/licensing.md).

| ADR | Decision | Status |
|---|---|---|
| [0001](docs/adr/0001-record-architecture-decisions.md) | Record decisions as ADRs | Accepted |
| [0002](docs/adr/0002-iceberg-table-format.md) | Apache Iceberg v2, merge-on-read defaults | Accepted |
| [0003](docs/adr/0003-polaris-rest-catalog.md) | Apache Polaris as the Iceberg REST catalog (Lakekeeper fallback) | Accepted |
| [0004](docs/adr/0004-rustfs-default-object-store.md) | RustFS as default S3 store (SeaweedFS fallback; MinIO rejected) | Accepted |
| [0005](docs/adr/0005-duckdb-and-trino-engines.md) | DuckDB (lite) + Trino (full) SQL engines | Accepted |
| [0006](docs/adr/0006-fastapi-control-plane-react-ui.md) | FastAPI control plane + React/TS UI | Accepted |
| [0007](docs/adr/0007-dagster-orchestrator.md) | Dagster OSS orchestrator (full profile) | Accepted |
| [0008](docs/adr/0008-mlflow-tracking-registry.md) | MLflow tracking + registry | Accepted |
| [0009](docs/adr/0009-keycloak-oidc.md) | Keycloak for OIDC | Accepted |
| [0010](docs/adr/0010-compose-profiles-no-k8s.md) | Compose lite/full profiles; no Kubernetes for first deployment | Accepted |
| [0011](docs/adr/0011-data-quality-framework.md) | Pandera default DQ; GX optional; Soda Core 4 rejected (ELv2) | Accepted |
| [0012](docs/adr/0012-lineage-openlineage.md) | OpenLineage contract; Marquez (lite) / OpenMetadata (opt-in) | Accepted |
| [0013](docs/adr/0013-modular-control-plane-and-lite-executor.md) | Modular monolith control plane, in-process lite executor, pipeline plugins | Accepted |
| [0014](docs/adr/0014-catalog-enforced-access-and-vended-credentials.md) | Catalog-enforced access, vended scoped credentials, engine hardening | Accepted |
| [0015](docs/adr/0015-lite-scheduler.md) | Built-in scheduler (cron, retries, backfills); amended by 0017: trigger authority in both profiles | Accepted (amended) |
| [0016](docs/adr/0016-ingestion-connectors.md) | Ingestion connectors: dlt for extraction only, writes through the platform catalog; encrypted connection secrets | Accepted |
| [0017](docs/adr/0017-dagster-executor-full-profile.md) | Full profile: Dagster executes runs (one op per step, shared step loop); control plane stays run of record and trigger authority; OpenLineage HTTP export to Marquez | Accepted |
| [0018](docs/adr/0018-trino-and-spark-engines.md) | Trino + Spark on the same Polaris tables: reader/writer catalogs with per-engine principals, rendered secrets, Trino over HTTPS with password users, SQL guard for Trino | Accepted |
| [0019](docs/adr/0019-notebooks-marimo.md) | Notebooks: marimo in a credential-free, internal-network container behind nginx `auth_request` on a separate notebook origin; notebook code reads data only through the API as the user (capped notebook tokens); headless runs as the caller | Accepted |
| [0020](docs/adr/0020-dashboards.md) | Native dashboards (Superset optional future): widgets are single SELECTs checked at save and refresh, run with the refreshing user's role, typed parameters bound by the engine, Postgres result cache with TTL, optional cron refresh as the owner; Apache ECharts 6.1.0 | Accepted |
| [0021](docs/adr/0021-table-maintenance.md) | Iceberg table maintenance as the built-in `table_maintenance` pipeline (engineers, dry run by default, never auto-scheduled): pyiceberg expiry + our file deletion, our orphan cleanup (72 h window, 1 h floor), compaction via pyiceberg overwrite (lite) or Spark `rewrite_data_files` (full) | Accepted |
| [0022](docs/adr/0022-ml-lifecycle-mlflow.md) | ML lifecycle: MLflow 3.17.1 on an internal network behind nginx `auth_request` on a separate ML origin (viewer reads, engineer writes, external-call features denied; no MLflow auth app), artefacts via the server proxy to a prefix-scoped RustFS identity; `train_tabular`/`batch_inference` pipelines (embargoed time split, deterministic, Iceberg snapshot lineage), audited promotion to `@champion`; CPU only | Accepted |
| [0023](docs/adr/0023-domain-applications.md) | Domain applications: Numerai Classic plugin on synthetic Numerai-shaped data (medallion with per-era rank features; reuses M4 training and batch scoring); `numerai_submit` refused on every path (flag `OLH_NUMERAI_SUBMISSIONS_ENABLED` off by default, no upload client in this release); Signals, Crypto and markets research deferred | Accepted |
| [0024](docs/adr/0024-governance-and-operations.md) | Governance and operations (M6): service accounts and hashed, role-capped, expiring API tokens; local-CA TLS front door on every browser origin; encrypted scheduled backups (`platform_backup`, AES-256-GCM, admin-only download, isolated restore) | Accepted |
| [0025](docs/adr/0025-mcp-server.md) | MCP server (M7): Streamable HTTP at `/api/mcp`, API-token auth, role-filtered read-only tools on the reader catalog, audited | Accepted |
| [0028](docs/adr/0028-prometheus-metrics.md) | Metrics: `/api/metrics` (prometheus-client 0.26.0), platform gauges computed from the control-plane DB at scrape time plus HTTP/SQL histograms by route template; access by `OLH_METRICS_TOKEN` or admin; Prometheus v3.17.0 with starter alert rules in the full profile (loopback only); Grafana not bundled (AGPL) | Accepted |
| [0029](docs/adr/0029-release-engineering.md) | Releases: tag `vX.Y.Z` runs `release.yml` (version/changelog check, tests, supply-chain checks) and pushes `ghcr.io/<owner>/openlakehouse/<name>:X.Y.Z` with SBOM and provenance; `scripts/release_check.py` keeps versions and the image list consistent; `OLH_IMAGE_PREFIX` deploys published images; CONTRIBUTING, Contributor Covenant 2.1, private advisories | Accepted |
| [0030](docs/adr/0030-workspace-assistant.md) | Workspace assistant: NL→SQL and explanations via any OpenAI-compatible endpoint (`OLH_ASSISTANT_URL`, off by default); opt-in Ollama 0.40.18 (`./olh assistant enable`, default model qwen2.5-coder:7b); prompt holds question + readable table schemas only, never rows; output must pass the SQL guard and use only context tables (one repair round); never executes; analyst role, audited | Accepted |
| [0031](docs/adr/0031-file-arrival-triggers.md) | File-arrival triggers: schedules with `watch_path` (`landing/<folder>/<glob>`) poll the landing zone every sensor interval and run the pipeline once per new file (`source` = the file), oldest first, never overlapping; baseline on first check; state (`seen`, `pending`) kept on the schedule; pipeline must declare `source` | Accepted |
| [0032](docs/adr/0032-single-sign-on.md) | Single sign-on: OIDC authorization code + PKCE with a confidential client; flow bound by a signed path-scoped cookie; strict ID-token checks (RS/PS/ES only); role from a group claim via `OLH_OIDC_ROLE_MAP` at every sign-in; just-in-time `oidc` accounts, no linking to local usernames; token handed over in the URL fragment | Accepted |
| [0033](docs/adr/0033-feature-views-and-training-sets.md) | Feature views (table, entity, event time, numeric features, availability lag, TTL) as control-plane metadata; `build_training_set` joins them point-in-time onto a label table into `gld_ml.training_<name>`, recording definition and source snapshots and checking its own output for leakage; no online store | Accepted |
| [0034](docs/adr/0034-catalog-environments.md) | Dev/test/prod catalog environments: one Polaris catalog per environment with prod's grants; runs, schedules, SQL and the Data Explorer pick one (prod default, DuckDB only outside prod); lineage/quality names `<env>:ns.table`; promotion copies the current snapshot in one commit, admin-only into prod, audited | Accepted |
| [0035](docs/adr/0035-per-user-catalog-principals.md) | Per-user Polaris principals (`olh_u_<id>`) for interactive catalog access: membership by platform role, each session scoped to one principal role by the effective role; revoked on downgrade, deleted on disable; pipelines keep service principals | Accepted |
| [0036](docs/adr/0036-model-serving.md) | Online model serving: `POST /api/ml/models/{name}/predict` by version or alias (default champion), instances or feature-table lookup as the caller, pyfunc with the training signature so results equal batch inference; LRU of 4 models in the API process, alias re-resolved every 30 s, audited | Accepted |
| [0037](docs/adr/0037-vulnerability-scanning.md) | Vulnerability scanning: `scripts/vuln_scan.py` audits the Python (pip-audit 2.10.1) and web (npm audit) locks and scans images with Grype 0.121.1 (checksum-pinned); fixable findings fail (Python any severity, npm/images high+critical) unless listed with a reason and review date in `scripts/vuln-exceptions.json`; CI scans deps and built images, releases scan before pushing; images apply OS security updates at build | Accepted |
| [0038](docs/adr/0038-opentelemetry-tracing.md) | OpenTelemetry tracing, off unless `OLH_OTEL_ENDPOINT`: request, outgoing HTTP (context propagated into Polaris), DuckDB statement and pipeline run/step spans, in the API and Dagster workers; ids, routes and counts only, never SQL text or user names; opt-in Jaeger 2.23.0 (`./olh tracing enable`) | Accepted |
| [0039](docs/adr/0039-scim-and-single-logout.md) | SCIM 2.0 provisioning (`OLH_SCIM_TOKEN`, roles from groups through the SSO role map, deprovisioning disables and ends sessions) and single logout (per-user session epoch; sign out everywhere with RP-initiated logout; OpenID Connect back-channel logout) | Accepted |
| [0040](docs/adr/0040-pytorch-and-gpu-training.md) | `pytorch-mlp` family in `train_tabular` (deterministic on CPU, logged as an MLflow model from code: state_dict + JSON, no pickle); torch CPU wheels by default; opt-in GPU training with `./olh gpu enable` (CUDA torch build argument, GPU reservation for api and dagster-daemon) | Accepted |
| [0042](docs/adr/0042-ci-minutes-budget.md) | CI minutes are a budget: fast jobs on every change; acceptance and arm64 builds only on non-draft PRs whose files need them (`scripts/ci_scope.py`) or by hand; the merge push to main runs only the fast jobs | Accepted |
| [0045](docs/adr/0045-workspace-agent.md) | Workspace agent: multi-turn chat on the Assistant page using the role-filtered read-only MCP tools as the user (audited); changes only as proposals the user approves (open query, approve pipeline run); rows go only to a local model unless `OLH_ASSISTANT_CLOUD_ROWS`; bounded steps; Ollama context 16,384 | Accepted |
| [0046](docs/adr/0046-ai-table-documentation.md) | AI-drafted table documentation: `POST /api/assistant/describe` drafts table and column descriptions from metadata only (never rows); engineers review and save them with `PUT /api/catalog/tables/{ns}/{table}/docs` in one Iceberg metadata commit | Accepted |
| [0047](docs/adr/0047-agent-streaming-and-saved-conversations.md) | Agent turns stream their tool steps as server-sent events (`POST /api/assistant/agent/stream`) and are saved to conversations private to their owner (list, reopen, delete); answer tokens are not streamed | Accepted |
| [0048](docs/adr/0048-ai-drafted-data-tests.md) | AI-drafted data tests for SQL models: `POST /api/assistant/model-tests` drafts tests from the query and schemas (no rows), validated by the saved-model parser and output columns, de-duplicated; nothing saved until an engineer saves the model | Accepted |
| [0049](docs/adr/0049-semantic-catalog-search.md) | Semantic catalog search: local `qwen3-embedding:0.6b` (Apache-2.0) via Ollama `/embeddings`; one metadata text per table (no rows), vectors cached in process by text hash; query with a retrieval instruction, limited to the caller's catalog; global search, `GET /api/catalog/semantic-search`, MCP `find_tables` | Accepted |
| [0050](docs/adr/0050-web-image-on-debian.md) | Web image on Debian trixie (`nginx-unprivileged:1.31.7-trixie`) instead of Alpine: Alpine's arm64 security updates lagged and blocked the release; health checks use curl | Accepted |
| [0051](docs/adr/0051-oauth-for-mcp-clients.md) | OAuth 2.1 sign-in for MCP clients: the workspace is the authorization server (RFC 9728/8414 discovery, Client ID Metadata Documents plus deprecated DCR, PKCE S256, resource-bound `mcp` access tokens, rotating refresh tokens with reuse detection, consent page, Settings > Connected apps) | Accepted |
| [0052](docs/adr/0052-mcp-write-tools-as-requests.md) | MCP write tools only file requests (`request_pipeline_run`, `request_table_docs`, `get_request`): opt-in, OAuth-connected people with `mcp:write` (403 step-up otherwise), checked when made, approved by that person on the Assistant page and run through the normal route as them; expire in 24 h | Accepted |
| [0053](docs/adr/0053-mcp-protocol-2026-07-28.md) | MCP revision 2026-07-28 beside the older revisions on one endpoint: stateless requests with `_meta` version and capabilities, `server/discover`, routing headers checked against the body (-32020), -32022 with supported versions, `resultType`, server info and private cache hints on results | Accepted |
| [0054](docs/adr/0054-more-agent-request-kinds.md) | Agents can also request a cron schedule (`request_schedule`, same checks as `POST /schedules`) and data tests to add to a SQL model (`request_model_tests`, new tests only), plus read tool `list_models`; same approval rules as ADR-0052 | Accepted |
| [0055](docs/adr/0055-agent-evaluations.md) | Built-in agent evaluations (`./olh assistant eval`): the real agent loop with the configured model over fake tools on an in-memory lake; 7 deterministic cases (answers, diagnosis, proposal, prompt-injection and write safety); per-case report, `--repeat`, `--json`, `--min-score` | Accepted |
| [0056](docs/adr/0056-always-allow-rules.md) | "Always allow" rules: from an approved pipeline-run request, the person lets that app connection (OAuth grant) start that exact run (pipeline + parameters) without asking; runs as them, 6 per hour per rule, removable in Settings, ended by disconnecting the app; nothing else is auto-approved | Accepted |
| [0057](docs/adr/0057-agent-memory.md) | Agent memory: the agent only proposes notes (`propose_memory`); the user saves them (session tokens only, 300 chars, 50 max) and can forget them; saved notes go into later conversations' system prompt as quoted preferences that never permit changes | Accepted |
| [0058](docs/adr/0058-agent-drafts-sql-models.md) | Agent drafts SQL models: engineers' agents get `propose_model`, checked like the create route (project, name, refs, one SELECT) through the audited `list_models` tool; nothing is created until the engineer clicks Create model | Accepted |
| [0059](docs/adr/0059-agent-drafts-dashboards.md) | Agent drafts dashboards: analysts' agents get `propose_dashboard` (1 to 6 widgets); each query is run as the caller with one row and chart fields must be its columns; only column names go back to the model; nothing is created until the user clicks Create dashboard | Accepted |
| [0060](docs/adr/0060-request-models-and-dashboards.md) | Connected AI tools can request SQL models and dashboards (`request_sql_model`, `request_dashboard`): same checks as the workspace agent's drafts (`drafts.py`), the approval card shows the SQL, approving creates them as the person | Accepted |
| [0061](docs/adr/0061-agent-edits-sql-models.md) | Agent proposes SQL model edits (`propose_model_edit`): shown as a line diff with removed columns and tests that would fail; applying sends the SQL it was based on (`expected_sql`) and gets 409 if the model changed meanwhile; models over 4,000 characters are refused | Accepted |
| [0062](docs/adr/0062-agent-edits-dashboards.md) | Agent proposes adding or changing one dashboard widget (`propose_dashboard_widget`); unnamed settings stay; the query is run as the caller; `expected_updated_at` gives 409 if the widget changed meanwhile; read tools `list_dashboards` and `get_dashboard` (definitions, no results) | Accepted |
| [0063](docs/adr/0063-warm-local-model.md) | Opening the Assistant page has the local model read the agent's instructions and tools in the background (one token, once per role and 5 minutes); instructions no longer name the user, so a role shares the cached prompt; cloud providers are never warmed | Accepted |
| [0064](docs/adr/0064-more-agent-evals.md) | Agent evaluations have 20 cases with three wordings each; a default run asks one wording per case, `--all-questions` asks all | Accepted |
| [0065](docs/adr/0065-agent-proposes-schedules-tests-docs.md) | The agent proposes cron schedules, data tests and table descriptions; the user confirms, and changes made meanwhile are kept or refused | Accepted |
| [0066](docs/adr/0066-data-quality-issues.md) | Failing data checks are listed across all tables: route, MCP tool for agents, and a card on the home page | Accepted |
| [0067](docs/adr/0067-numbers-must-be-looked-up.md) | Code compares the numbers in an agent answer with what it looked up; the model gets one chance to correct, then the page shows a warning | Accepted |
| [0068](docs/adr/0068-what-uses-a-table.md) | What reads a table or column is taken from stored SQL and lineage: route, MCP tool, "Used by" card, and a warning on model edits | Accepted |
| [0069](docs/adr/0069-questions-on-a-schedule.md) | The assistant answers questions on a schedule, as their owner and read-only, into one private conversation | Accepted |
| [0070](docs/adr/0070-scheduled-answers-where-you-look.md) | The home page shows the newest scheduled answers, and the agent proposes scheduling a question | Accepted |
| [0071](docs/adr/0071-assistant-explains-failed-runs.md) | The assistant explains failed runs that nobody started by hand: local model only, as a viewer, once a day per error | Accepted |
| [0072](docs/adr/0072-failing-pipelines.md) | Failing pipelines, by their latest finished run, in one list for people and agents | Accepted |
| [0073](docs/adr/0073-fixes-for-failed-models.md) | The assistant proposes fixes for failed SQL models; the engine plans every proposed model first | Accepted |
| [0074](docs/adr/0074-apps-request-model-edits.md) | Connected apps request edits to SQL models, shown as a diff to approve | Accepted |
| [0075](docs/adr/0075-model-evaluations-on-free-runners.md) | Agent evaluations with a real local model on free hosted runners | Accepted |
| [0076](docs/adr/0076-instructions-for-offered-tools-only.md) | The agent reads only the instructions for the tools it is offered | Accepted |
| [0077](docs/adr/0077-queries-in-answers-become-cards.md) | A query in an answer gets the card of a proposed one | Accepted |
| [0078](docs/adr/0078-help-small-models-over-common-slips.md) | Code catches the common slips of small models | Accepted |
| [0079](docs/adr/0079-widget-drafts-and-role-limits.md) | Widget drafts fill in what is obvious, and the agent knows its role's limits | Accepted |
| [0080](docs/adr/0080-the-agent-knows-the-date.md) | The agent knows today's date | Accepted |
| [0081](docs/adr/0081-no-claims-without-a-proposal.md) | An answer may not claim a change that was not proposed | Accepted |
| [0082](docs/adr/0082-usage-lookups-say-what-they-do-not-know.md) | Usage lookups say what they do not know | Accepted |
| [0083](docs/adr/0083-three-more-slips-that-the-platform-can-see.md) | Three more slips that the platform can see | Accepted |
| [0084](docs/adr/0084-undo-for-models-and-dashboards.md) | Every change to a SQL model or dashboard keeps the version before it | Accepted |
| [0085](docs/adr/0085-a-clear-request-gets-no-way-out.md) | A clear request gets no way out | Accepted |
| [0086](docs/adr/0086-restricted-schemas.md) | Restricted schemas | Accepted |
| [0087](docs/adr/0087-projects-as-files.md) | Projects as text files | Accepted |
| [0088](docs/adr/0088-notebook-history.md) | History and undo for notebooks | Accepted |
| [0089](docs/adr/0089-duckdb-2.md) | DuckDB 2.0 with the SQL meaning of 1.5 | Accepted |
| [0090](docs/adr/0090-coding-agents-work-on-projects.md) | Connected coding agents work on a project as files | Accepted |
| [0091](docs/adr/0091-assistant-drafts-notebooks.md) | The assistant drafts notebooks without writing Python | Accepted |
| [0092](docs/adr/0092-build-after-approval.md) | Build what a change touched | Accepted |
| [0093](docs/adr/0093-acceptance-before-release.md) | A release passes the full acceptance run first | Accepted |
| [0094](docs/adr/0094-change-table-columns.md) | Change the columns of a table, and go back | Accepted |
| [0095](docs/adr/0095-column-lineage.md) | Follow a column through the SQL models | Accepted |
| [0096](docs/adr/0096-metrics.md) | Metrics defined once, asked for by name | Accepted |
| [0097](docs/adr/0097-metric-alerts.md) | Alerts on metrics, without a model | Accepted |
| [0098](docs/adr/0098-ai-columns.md) | AI columns: pipeline `ai_columns` has the local model label, extract or write from text row by row into a new table; only new and changed rows, checked answers, three-row preview | Accepted |
| [0099](docs/adr/0099-search-rows-by-meaning.md) | Search rows by meaning: vectors from the local embedding model in `<table>_search`, compared in DuckDB; Preview tab, API and tool `search_rows` | Accepted |
| [0100](docs/adr/0100-documents-as-rows.md) | Documents as rows: `ingest_file` reads PDF, Word, PowerPoint, HTML, Markdown and text into passages, parsed in a limited process of its own | Accepted |
| [0101](docs/adr/0101-read-scans.md) | Scanned pages and pictures are read by a small open vision model on the local model server (`glm-ocr`), off by default | Accepted |
| [0102](docs/adr/0102-load-files-in-the-chat.md) | The assistant sees which files were uploaded and proposes loading them; files can be added in the chat | Accepted |
| [0103](docs/adr/0103-metric-lookups.md) | A metric can be split by columns of other tables; the platform writes a join that cannot count twice | Accepted |
| [0104](docs/adr/0104-why-a-metric-changed.md) | The platform compares two periods and finds the groups that made a metric change; the model only words it | Accepted |
| [0105](docs/adr/0105-alerts-say-why.md) | An alert that reaches its limit stores the groups that made the difference, without a model | Accepted |
| [0106](docs/adr/0106-alerts-by-asking.md) | The assistant proposes alerts on metrics, checked and with the current value; the user confirms | Accepted |
| [0107](docs/adr/0107-unusual-values.md) | Alerts for unusual values compare with the median of the metric's own history, without a model | Accepted |
| [0108](docs/adr/0108-review-all-metrics.md) | One review of all metrics against their own history, unusual ones first, without a model | Accepted |
| [0109](docs/adr/0109-metric-forecasts.md) | Forecast a metric with the simple method that was closest on its recent past, and its errors there as the range | Accepted |
| [0110](docs/adr/0110-share-a-restricted-schema.md) | A role per shared restricted schema in Polaris, given to the principals of chosen people; not for models, apps or notebooks | Accepted |
| [0111](docs/adr/0111-metric-goals.md) | One goal per metric as part of its definition; the expected end is the value so far plus a forecast of the days left | Accepted |
| [0112](docs/adr/0112-ask-from-the-home-page.md) | The Home page starts with a question to the assistant; a question is only sent at once from inside the app, never from a link | Accepted |
| [0113](docs/adr/0113-checked-answers.md) | An engineer confirms the query for a question; the assistant uses it for close questions, and says so only when exactly that query ran | Accepted |
| [0114](docs/adr/0114-share-with-a-group.md) | Share a restricted schema with a group from the identity provider; membership is looked up for each session, so leaving the group ends the access | Accepted |
| [0115](docs/adr/0115-real-weather.md) | A medallion on real data: daily weather of US government stations from NOAA (public domain), with a location dimension and a daily fact table | Accepted |
| [0116](docs/adr/0116-real-exchange-rates.md) | Real daily exchange rates of the European Central Bank replace the generated market prices; names stay, the generated rows are removed | Accepted |
| [0117](docs/adr/0117-real-company-filings.md) | Yearly figures of US listed companies from the SEC as a star schema; each installation names its own contact | Accepted |
| [0118](docs/adr/0118-crypto-futures.md) | Daily prices and funding of crypto futures from Hyperliquid, read only; none of the data is in the repository | Accepted |
| [0119](docs/adr/0119-numerai-tournament-data.md) | Numerai's real tournament data, downloaded by each installation and never part of the repository; submissions stay refused | Accepted |
| [0120](docs/adr/0120-futures-positions.md) | Weekly positions in US futures markets from the CFTC as a star schema by market and report | Accepted |
| [0121](docs/adr/0121-commodity-prices.md) | Monthly commodity prices since 1960 from the World Bank as a star schema that joins to the futures positions; `openpyxl` reads the workbook | Accepted |
| [0122](docs/adr/0122-farm-goods.md) | Harvests, trade and stocks of farm goods by country from the USDA as a star schema with a country dimension that joins to the commodity prices | Accepted |
| [0123](docs/adr/0123-interest-rates.md) | Daily interest rates of US government bonds since 1990 from the US Treasury, with a dimension of maturities and one row a day for the yield curve | Accepted |
| [0124](docs/adr/0124-offer-to-load-missing-data.md) | The assistant offers the pipeline that would load what a question is about, when nobody has run it yet | Accepted |
| [0125](docs/adr/0125-countries.md) | Countries of the world as a location dimension with 27 yearly figures since 1960 from the World Bank | Accepted |
| [0126](docs/adr/0126-euro-area-rates.md) | Interest rates of the euro area from the ECB as two more curves next to those of the US | Accepted |
| [0127](docs/adr/0127-national-debt.md) | The US national debt by day and by kind of security, with its interest, from the US Treasury | Accepted |
| [0128](docs/adr/0128-real-data-list.md) | A list of the real data on the home page, to load each source with one click and open its dashboard | Accepted |
| [0129](docs/adr/0129-keep-real-data-up-to-date.md) | Each real data source names its schedule, made with one click or by the assistant | Accepted |
| [0130](docs/adr/0130-company-quarters.md) | Quarterly figures of US companies; the last quarter is calculated from the year and marked | Accepted |
| [0131](docs/adr/0131-interest-on-the-debt.md) | What the interest on the US national debt really costs by month, checked against the Treasury's own sum | Accepted |
| [0132](docs/adr/0132-european-economies.md) | Monthly prices, jobs, interest and industry of European countries from Eurostat, with the key of the countries of the world | Accepted |
| [0133](docs/adr/0133-maps.md) | Maps of countries on dashboards, with shapes that are part of the web app | Accepted |
| [0134](docs/adr/0134-joins.md) | Pipelines and metrics name how tables join; people see it on each table and assistants with its columns | Accepted |
| [0135](docs/adr/0135-electricity.md) | Electricity of every country by source, by year and by month, from Ember under CC BY 4.0 | Accepted |
| [0136](docs/adr/0136-values-written-otherwise.md) | The assistant is told how a table writes a value that its query did not find | Accepted |
| [0137](docs/adr/0137-central-banks.md) | Policy rates of central banks and inflation by month, from the Bank for International Settlements | Accepted |
| [0138](docs/adr/0138-search-brings-columns.md) | The assistant's table search brings the columns and joins of the best tables | Accepted |
| [0139](docs/adr/0139-mixed-periods.md) | A query that joins the rows of every year is noticed, as wrong joins are | Accepted |
| [0140](docs/adr/0140-us-banks.md) | Banks of the United States with their places, quarters and failures, from the FDIC | Accepted |
| [0141](docs/adr/0141-corrected-queries.md) | A query with a column of the wrong table comes back corrected, and codes are explained | Accepted |
| [0142](docs/adr/0142-maps-of-states.md) | Maps of the states of the USA on dashboards | Accepted |
| [0143](docs/adr/0143-house-prices.md) | US house prices by state and city, from the FHFA | Accepted |
| [0144](docs/adr/0144-house-prices-of-countries.md) | House prices of 57 countries, with the policy rates | Accepted |
| [0145](docs/adr/0145-maps-of-points.md) | Maps of points with latitude and longitude | Accepted |
| [0146](docs/adr/0146-foreign-holders-of-us-securities.md) | Foreign holders of American securities, from the US Treasury | Accepted |
| [0147](docs/adr/0147-auctions-of-us-debt.md) | Auctions of US government debt, from two services of the Treasury | Accepted |
| [0148](docs/adr/0148-company-events.md) | Filings and events of companies, from the SEC | Accepted |
| [0149](docs/adr/0149-company-money.md) | Investments, dividends, buybacks, cash and debt of companies | Accepted |
| [0150](docs/adr/0150-us-budget.md) | The budget and the cash of the US government | Accepted |
| [0151](docs/adr/0151-asked-and-answered.md) | Queries that do not answer the question | Accepted |
| [0152](docs/adr/0152-open-interest.md) | Open interest of every coin, and funding at other exchanges | Accepted |
| [0153](docs/adr/0153-government-contracts.md) | What the US government buys, from USAspending.gov | Accepted |
| [0156](docs/adr/0156-complaints-about-banks.md) | Complaints about banks and lenders, from the CFPB | Accepted |
| [0157](docs/adr/0157-figures-of-a-whole-year.md) | Figures of a whole year are not added up over months | Accepted |
| [0158](docs/adr/0158-hedge-funds-and-funding.md) | Hedge funds, repo and money market funds, from the Office of Financial Research | Accepted |
| [0159](docs/adr/0159-large-economies-and-forecasts.md) | Large economies by month and their forecasts, from the OECD | Accepted |
| [0160](docs/adr/0160-what-is-new-in-the-data.md) | What is new in the data: records and large moves, calculated and not guessed | Accepted |
| [0161](docs/adr/0161-storms-and-earthquakes.md) | Storms and their damage in the USA, and earthquakes worldwide | Accepted |
| [0162](docs/adr/0162-us-counties.md) | People, income, output and house prices of US counties | Accepted |
| [0163](docs/adr/0163-emissions.md) | CO2 and greenhouse gases of every country since 1750 | Accepted |
| [0164](docs/adr/0164-currencies.md) | What the currencies of the world are worth | Accepted |
| [0165](docs/adr/0165-forecast-any-series.md) | Forecast any series, not only metrics | Accepted |
| [0166](docs/adr/0166-government-grants.md) | What the US government gives: grants, with and without Medicaid | Accepted |
| [0167](docs/adr/0167-open-periods.md) | The assistant notices figures of a period that is not published in whole | Accepted |
| [0168](docs/adr/0168-what-countries-owe.md) | What households, companies and governments owe, from the BIS | Accepted |
| [0169](docs/adr/0169-sums-worked-out-again.md) | Numbers the assistant works out are worked out again | Accepted |
| [0170](docs/adr/0170-alert-direction.md) | An alert for the wrong direction is sent back | Accepted |
| [0171](docs/adr/0171-us-flights.md) | Every flight inside the USA, one row each | Accepted |
| [0172](docs/adr/0172-small-business-loans.md) | Two million small business loans and how they ended, without the borrowers | Accepted |
| [0173](docs/adr/0173-models-that-answer-yes-or-no.md) | Models that answer yes or no, from text and numbers, with a warning about columns that give the answer away | Accepted |
| [0174](docs/adr/0174-ask-for-a-model-in-words.md) | Ask the assistant for a model; code picks the columns and leaves out those that tell the answer | Accepted |
| [0175](docs/adr/0175-medicare-and-medicaid.md) | What Medicare and Medicaid spend on drugs and care, checked against its own totals | Accepted |
| [0176](docs/adr/0176-us-election-money.md) | Money in US election campaigns, without private donors, made-up filings marked, each campaign once | Accepted |
| [0177](docs/adr/0177-an-open-foundation-model-for-tables.md) | TabICL, an open foundation model for tables, as a model family that reads rows and is not trained | Accepted |
| [0178](docs/adr/0178-pick-the-best-kind-of-model.md) | `model_family=best` compares all families on the later training rows and trains the best; the assistant proposes it | Accepted |
| [0179](docs/adr/0179-check-models-on-new-rows.md) | `check_model` measures models on rows newer than all they have seen and says when to train again; it never promotes | Accepted |
| [0180](docs/adr/0180-ask-a-model-about-one-case.md) | A trained model answers for a case of which only some inputs are known; the assistant can ask it | Accepted |
| [0181](docs/adr/0181-road-deaths-and-recalls.md) | Deadly crashes on US roads since 1975 and vehicle recalls, one meaning of each code, people only in groups | Accepted |
| [0182](docs/adr/0182-rebuild-the-catalog-from-the-storage.md) | A lost catalog is rebuilt from the metadata files of the tables; lists first, never touches a known table | Accepted |
| [0183](docs/adr/0183-models-that-choose-one-of-several-labels.md) | A text target gives a model that chooses one of up to 20 labels, one yes/no model for each, judged against the most common label | Accepted |
| [0184](docs/adr/0184-us-air-quality.md) | Air quality of US counties by day, measuring stations as a dimension, trends only at the same stations | Accepted |
| [0185](docs/adr/0185-places-join-by-distance.md) | One SQL function for the distance of two places on both engines, tables with coordinates tell the assistant how to use it | Accepted |
| [0186](docs/adr/0186-us-moves-and-incomes.md) | Moves between US counties and states and incomes by county, from tax returns, compared with the sums of the source | Accepted |
| [0187](docs/adr/0187-us-colleges.md) | Colleges of the USA, their prices and what graduates earn, from the College Scorecard, each figure in the school year that it is about | Accepted |
| [0188](docs/adr/0188-county-profiles.md) | One row for each US county from the Gold tables of other domains, with ranks and similar counties | Accepted |
| [0189](docs/adr/0189-us-health.md) | Health of US counties, causes of death and overdoses from the open data of the CDC, with the estimate for late reports | Accepted |
| [0190](docs/adr/0190-rows-without-a-name.md) | The assistant notices rows of a result that do not say what they are about, and which columns tell them apart | Accepted |
| [0191](docs/adr/0191-names-for-codes.md) | The assistant gets the names of the codes in a result from the dimension that the table declares | Accepted |
| [0192](docs/adr/0192-maps-of-counties.md) | Maps colour the counties of the USA, with old and new counties, and a few extremes do not take all colours | Accepted |
| [0193](docs/adr/0193-us-regulations.md) | Rules, proposed rules and presidential documents of the US government from the Federal Register | Accepted |
| [0194](docs/adr/0194-ai-models-chips-and-data-centers.md) | AI models, benchmarks, chips, data centers and companies from Epoch AI | Accepted |
| [0195](docs/adr/0195-what-insiders-buy-and-sell.md) | What insiders buy and sell of their own company, from their reports to the SEC | Accepted |
| [0196](docs/adr/0196-who-raises-private-money.md) | Who raises private money in the USA, from the notices to the SEC, with only the new money in each | Accepted |
| [0197](docs/adr/0197-try-only-the-sources-that-changed.md) | On a pull request, ask only the public sources whose own code changed | Accepted |
| [0198](docs/adr/0198-company-profiles.md) | One row for each US listed company from the Gold tables of the SEC pipelines, with ranks among all and in its industry, and similar companies | Accepted |
| [0199](docs/adr/0199-kinds-that-stay-apart.md) | The assistant is told when its query mixes kinds of rows that must stay apart, or ranks only names that it chose itself | Accepted |
| [0200](docs/adr/0200-follow-database-changes.md) | Bronze follows new, changed and deleted rows of a PostgreSQL table from the database's own log, without another service | Accepted |
| [0201](docs/adr/0201-the-whole-corrected-query.md) | When a query misses what the question says, the assistant gets the whole corrected query, not only the condition | Accepted |
| [0202](docs/adr/0202-tell-people-outside.md) | Failed runs and alerts are told by chat, phone, e-mail or webhook, where an admin sets that up, with a link and without data | Accepted |
| [0203](docs/adr/0203-country-profiles.md) | A profile of every country in one row from the Gold tables of seven pipelines, with ranks and the countries most like it | Accepted |
| [0204](docs/adr/0204-security-flaws.md) | Every publicly known security flaw with maker, severity and kind of mistake, and which are used in attacks, from the NVD, CISA, EPSS and CWE | Accepted |
| [0205](docs/adr/0205-the-last-year-in-the-data.md) | Where the data ends before today, the assistant counts the last year from the end of the data and says when that is | Accepted |
| [0206](docs/adr/0206-only-changed-tables-are-read-again.md) | Pages about all tables ask the catalog for each with the caller\'s rights, and read again only what changed | Accepted |
| [0207](docs/adr/0207-the-climate-of-every-us-county.md) | Monthly temperature, rain and drought of every US county since 1895 from NOAA, against the mean of 1991 to 2020 | Accepted |
| [0208](docs/adr/0208-figures-that-are-counted.md) | The assistant notices when a figure is counted where it should be added up, and gets the corrected query | Accepted |
| [0209](docs/adr/0209-climate-in-county-profiles.md) | The county profiles have the heat of July, the cold of January and the rain, each as the mean of ten years | Accepted |
| [0210](docs/adr/0210-businesses-and-jobs-by-county.md) | Businesses, jobs and wages of every US county by industry since 2012, with one table for each level | Accepted |
| [0211](docs/adr/0211-new-homes-by-county.md) | New homes of every US county by building permits, whole years and the year so far in different tables | Accepted |
| [0212](docs/adr/0212-us-nonprofits.md) | Every US nonprofit from the list of the IRS, and contact persons and streets are never stored | Accepted |
| [0213](docs/adr/0213-international-football.md) | International football: strength by Elo, and a forecast that is measured | Accepted |
| [0214](docs/adr/0214-descriptions-follow-the-version.md) | Descriptions of tables follow the version, except those that a person wrote | Accepted |
| [0215](docs/adr/0215-war-and-organized-violence.md) | War and organized violence from UCDP: checked events, and preliminary ones of this year marked | Accepted |
| [0216](docs/adr/0216-the-most-is-not-the-highest-change.md) | The assistant notices when it ranks by a change in percent although the question asks for the most | Accepted |
| [0217](docs/adr/0217-refugees-and-asylum.md) | Refugees, displaced people and asylum from the UN Refugee Agency, with half a year marked as such | Accepted |
| [0218](docs/adr/0218-the-search-by-meaning-remembers.md) | Vectors of table descriptions are kept in the control database and made in the background, so no question waits for them | Accepted |
| [0219](docs/adr/0219-tools-for-drafts-when-asked.md) | The assistant reads the tools for drafts only when something is to be made or changed, or when the model asks for them | Accepted |
| [0220](docs/adr/0220-the-change-of-an-older-year.md) | The assistant is told between which years a change lies when it reads one of an older year | Accepted |
| [0221](docs/adr/0221-no-answer-from-a-rejected-result.md) | The corrected query runs when the model repeats a wrong one, and an answer from a rejected result is questioned and marked | Accepted |
| [0222](docs/adr/0222-look-before-saying-no.md) | The assistant searches the tables itself before it says that there is no data | Accepted |
| [0223](docs/adr/0223-the-column-with-the-whole-value.md) | A filter without a match is sent to the column that has the whole value, before similar values | Accepted |
| [0224](docs/adr/0224-promises-distances-and-made-up-days.md) | Promised proposals are followed up, distance_km is explained as a function, and a period that begins too early is corrected | Accepted |
| [0225](docs/adr/0225-a-count-is-not-a-yes-or-no.md) | A count that a query compares with 1 as if it were a yes or no is explained, with its highest value | Accepted |
| [0226](docs/adr/0226-money-does-not-say-how-many.md) | A metric in money or percent is not an answer to how many | Accepted |
| [0227](docs/adr/0227-the-last-step-keeps-the-tools.md) | The last step keeps the tools in the prompt, so that a local model does not read everything again | Accepted |
| [0228](docs/adr/0228-what-medicines-cost.md) | Prices of medicines in US pharmacies by month since 2013, with changes of the same packages only | Accepted |
| [0229](docs/adr/0229-search-tables-by-meaning-and-words.md) | Tables are searched by meaning and by words, and by words alone without an embedding model | Accepted |
| [0230](docs/adr/0230-ask-a-stopped-model-again.md) | A local model that stopped in the middle of an answer is asked once more | Accepted |
| [0231](docs/adr/0231-sums-of-repeated-rows.md) | A sum over rows that a join repeats is found by asking the joined table | Accepted |
| [0232](docs/adr/0232-how-americans-live.md) | How Americans live, from the files of the American Community Survey, with columns found by their meaning | Accepted |
| [0233](docs/adr/0233-both-halves-of-a-question.md) | A question in two parts gets an answer to both, instead of an offer | Accepted |
| [0234](docs/adr/0234-counts-and-names.md) | A count keeps no filter of a metric, and a key gets the name beside it | Accepted |
| [0235](docs/adr/0235-state-profiles.md) | A profile of every US state in one row from the Gold tables of ten pipelines, with ranks and the states most like it | Accepted |
| [0236](docs/adr/0236-newest-year-second-list.md) | The assistant takes the newest whole year when none is named, and looks up a second ranking by itself | Accepted |
| [0237](docs/adr/0237-more-than-there-are.md) | A question for three bachelor's degrees is not answered with bachelor and master | Accepted |
| [0238](docs/adr/0238-how-the-planet-changes.md) | How the planet changes: temperature since 1850, gases in the air, sea ice and sea level from the agencies that measure them, against 1850 to 1900 | Accepted |
| [0239](docs/adr/0239-read-the-best-tables-before-saying-no.md) | Before the assistant says that there is no data, it reads the tables that fit the question best | Accepted |
| [0240](docs/adr/0240-population-to-2100.md) | People of every country since 1950 and to 2100 from the UN, with the limits of the forecast beside each number | Accepted |
| [0241](docs/adr/0241-rocket-launches-and-objects-in-orbit.md) | Every rocket launch into orbit since 1957 with its launch site, and every satellite and piece of debris, from GCAT | Accepted |
| [0242](docs/adr/0242-a-search-by-name-points-to-the-topic.md) | A search by name that finds nothing says which tables are about the text | Accepted |
| [0243](docs/adr/0243-ages-the-future-and-space-in-country-profiles.md) | Ages, migration, the forecast to 2050, satellites and rocket launches in the country profiles, and ties told | Accepted |
| [0244](docs/adr/0244-who-owns-the-wealth-of-the-usa.md) | Wealth of US households since 1989 by wealth, income, age, generation, education and race, from the Federal Reserve | Accepted |
| [0245](docs/adr/0245-a-number-that-no-row-has.md) | Tell the assistant which numbers and days a column has when no row meets its condition, and when it sorted the wrong way | Accepted |
| [0246](docs/adr/0246-the-last-draft-counts.md) | Of several drafts of one thing in an answer the last one counts, and filler words in a metric mean empty; MiniCPM5-15B-A2.5B checked | Accepted |
| [0247](docs/adr/0247-who-enters-the-usa-by-land.md) | People, cars and trucks that enter the USA from Mexico and Canada, by border crossing and month since 1996 | Accepted |
| [0248](docs/adr/0248-hurricanes.md) | Hurricanes of the Atlantic since 1851 and of the Pacific since 1949 with tracks, landfalls and this season, from the National Hurricane Center | Accepted |
| [0249](docs/adr/0249-an-answer-that-is-put-off.md) | Send the assistant back to the tables when its answer only says what it would query next | Accepted |
| [0250](docs/adr/0250-what-is-in-food.md) | What is in 13,600 foods, for 100 g and a usual portion, from FoodData Central of the US Department of Agriculture | Accepted |
| [0251](docs/adr/0251-daily-money-of-the-us-government.md) | What the US government takes in and pays out on each working day since 2005, in themes that stay the same, from the Daily Treasury Statement | Accepted |
| [0252](docs/adr/0252-an-answer-that-stops-before-the-newest-year.md) | An answer that leaves out the newest years of its own result is sent back once | Accepted |
| [0253](docs/adr/0253-occupations-and-ai.md) | 1,016 occupations with skills, tasks and software from O*NET, with the use of AI and robots in each from the Anthropic Economic Index | Accepted |
| [0254](docs/adr/0254-a-list-of-the-real-data-that-writes-itself.md) | The list of all real data is written from the pipelines, a test keeps it up to date, and the README shows what there is | Accepted |
| [0255](docs/adr/0255-what-the-assistant-sends.md) | The Assistant page says what goes to which model, and earlier answers that rest on rows stay with the local model | Accepted || [0154](docs/adr/0154-trading-activity-of-us-stocks.md) | How US stocks and funds are traded, from the SEC | Accepted |
| [0256](docs/adr/0256-signs-and-digits-in-answers.md) | A fall that the assistant writes as a rise is sent back, and the model reads numbers without needless digits | Accepted || [0155](docs/adr/0155-what-large-investors-hold.md) | What large investors hold, from their reports to the SEC | Accepted |
| [0257](docs/adr/0257-us-mortgages.md) | Every application for a mortgage in the United States since 2018, counted by year, state, group and lender by the service of the CFPB | Accepted |
| [0258](docs/adr/0258-online-feature-store.md) | An online feature store in the control-plane database: the newest values of feature views by key, and models that answer from them | Accepted |
| [0259](docs/adr/0259-market-stress.md) | Stress in financial markets by day since 2000, from the Financial Stress Index of the US Office of Financial Research | Accepted |
| [0260](docs/adr/0260-late-years.md) | A year that a source publishes late is a warning, a hole between two years is an error | Accepted |
| [0261](docs/adr/0261-answer-before-reading-ahead.md) | The tables of an answer are read at once and before the tables that are read ahead | Accepted |
| [0262](docs/adr/0262-planets-of-other-stars.md) | Planets around other stars from the NASA Exoplanet Archive, a second pipeline of the space domain | Accepted |
| [0044](docs/adr/0044-free-first-open-model-providers.md) | One model provider chain for AI features: local endpoint first, then opted-in free cloud tiers on open-weight models (OpenRouter, Cerebras, Groq, Hugging Face) with fallback on any failure; local tiers by host RAM (bonsai-2:9b, inkling-2-mini:26b-a5b, qwen4:35b-a3b); reasoning off locally by default; Ollama 0.40.24 | Accepted |
| [0043](docs/adr/0043-public-repository.md) | Public repository: history scanned before the switch; fork-safe workflows (no `pull_request_target`, read-only token by default, actions pinned to commit SHAs, checkout without persisted credentials) | Accepted |
| [0041](docs/adr/0041-arm64-images.md) | Multi-platform release images (linux/amd64 + linux/arm64, each scanned), built under QEMU on hosted runners; CI builds every image for arm64 and smoke-tests the arm64 api image | Accepted |
| [0027](docs/adr/0027-table-change-triggers.md) | Table-change triggers: schedules with `watch_tables` polled by the built-in scheduler every `OLH_SENSOR_INTERVAL_S` (30 s) through the reader catalog; baseline first, fire once per change, ignore snapshots written by the schedule's own runs (`olh.run_id`), pending while a run is active; Dagster sensors not used | Accepted |
| [0026](docs/adr/0026-sql-models.md) | SQL models (M2): native dbt-style SELECT models with `{{ ref() }}` per project, built by the `sql_models` pipeline in DAG order, data tests before write, full-refresh Iceberg materialization with additive schema evolution, ownership property; dbt-core and SQLMesh not adopted | Accepted |

## Decision log (small decisions not worth an ADR)
- 2026-10-11 Pinned: Polaris 1.8.0, RustFS 1.0.1, Postgres 17.11, pyiceberg 0.12.0 (+pyiceberg-core), DuckDB 1.5.6.
- 2026-10-11 Polaris JDBC persistence needs `?currentSchema=polaris_schema` and a pre-created schema (Polaris ≥1.8).
- 2026-10-11 Polaris root bootstrap credentials are passed via a temp file, not argv (admin tool logs argv).
- 2026-10-11 Image builds accept an optional CA bundle build secret (`OLH_BUILD_CA_BUNDLE`) for TLS-intercepting proxies.
- 2026-10-11 Lineage stored in the control plane DB + OpenLineage events until Marquez lands (M2).
- 2026-10-11 Pinned for the full profile: Dagster 1.13.26 (dagster-webserver/-graphql 1.13.26, dagster-postgres 0.29.26) and Marquez 0.51.1 (API + web; newest published image as of 2026-10-11, released 2025-03-27 — release cadence still stalled, see ADR-0012).
- 2026-10-11 Dagster instance storage uses `postgresql+psycopg2`: SQLAlchemy 2.1 maps `postgresql://` to psycopg 3, which dagster-postgres 0.29 does not handle ("the connection is closed").
- 2026-10-11 Marquez runs with our own config (no OpenSearch, credentials from env, no request log) instead of the image's dev config.
- 2026-10-11 Data quality in M1 uses built-in checks recorded per run; Pandera arrives with M2.
- 2026-10-11 Pinned for the full-profile engines: Trino 483 (`trinodb/trino:483`), Spark image `apache/spark:4.1.3-scala2.13-java21-python3-ubuntu`, Iceberg 1.12.0 jars (`iceberg-spark-runtime-4.1_2.13`, `iceberg-aws-bundle`, SHA-512 checked at build), Python `trino` 0.340.0 and `sqlglot` 30.22.0 (API), `pyspark-client` 4.1.3 + `grpcio-status` 1.84.0 + `googleapis-common-protos` 1.75.5 (e2e test image only).
- 2026-10-11 Trino password files use PBKDF2 (HMAC-SHA1, 100k iterations, Trino's format); Trino rejects passwords over plain HTTP, so the coordinator serves HTTPS on 8443 with a certificate generated by the API.
- 2026-10-11 Trino `DROP TABLE` is not supported against Polaris while `drop-with-purge` stays disabled; enabling purge is deferred (interacts with backups).
- 2026-10-11 Pinned for notebooks: `marimo` 0.25.1 and `altair` 6.3.0 (notebook image only; the API image installs every workspace package except `openlakehouse-notebooks`). Notebook origin on its own port (`OLH_NOTEBOOK_PORT`, 8082) rather than an iframe on the workspace origin.
- 2026-10-11 `POST /api/notebooks/{project}/{name}/run` is viewer+ (not engineer+ as first planned): it runs engineer-authored code with the caller's own capped token, so a viewer gains nothing they could not do through the API.
- 2026-10-11 Pinned for dashboards: `echarts` 6.1.0 (Apache-2.0; brings `zrender` 6.1.0 BSD-3-Clause and `tslib` 2.3.0 0BSD), tree-shaken, lazy Dashboards chunk 562 KB / 189 KB gzip.
- 2026-10-11 `pyspark-client` 4.1.3 (+ `grpcio-status` 1.84.0, `googleapis-common-protos` 1.75.5) moved from the e2e image into the API package: the full-profile maintenance pipeline compacts through Spark Connect. The e2e image inherits it from the API image.
- 2026-10-11 Dashboard refresh is analyst+ (viewers read the cache): viewers cannot run SQL anywhere on the platform.
- 2026-10-11 `OLH_SPARK_CONNECT_URL` moved into the shared platform environment so the Dagster code location (full profile executor) can compact with Spark too.
- 2026-10-11 Connection names, hosts and header names are validated with `re.fullmatch` (a trailing newline passed `re.match` + `$`).
- 2026-10-17 Pinned for ML (ADR-0022): MLflow server 3.17.1 (own image, hashed requirements, `psycopg[binary]` 3.3.6, boto3 1.43.114); client `mlflow-skinny` 3.17.1, scikit-learn 1.9.1, skops 0.16.0, scipy 1.18.1, lightgbm 4.7.0, `xgboost-cpu` 3.4.1 (no bundled CUDA/NCCL), catboost 1.2.10; `libgomp1` 12.2.0-14+deb12u1 in the API image (LightGBM/XGBoost OpenMP runtime).
- 2026-10-17 MLflow job execution disabled (`MLFLOW_SERVER_ENABLE_JOB_EXECUTION=false`): the huey job runner (GenAI scorers) made a 2-worker server exceed 1 GiB at start-up.
- 2026-10-17 sklearn models are saved with skops (MLflow 3 default) with an explicit trusted-types list per family (`numpy.dtype`; `sklearn.tree._tree.Tree` for random forests) instead of pickle.
- 2026-10-17 MLflow security headers are replaced, not duplicated, on the ML origin (`proxy_hide_header` for each header nginx sets).
- 2026-10-20 M5 (ADR-0023): new workspace package `openlakehouse-numerai` depends only on `openlakehouse-api` and `numpy==2.5.4` (already pinned). No new third-party dependency, so no new licence. `numerapi` and any Numerai client are not added.
- 2026-10-20 Submission gate: `Settings.numerai_submissions_enabled` (env `OLH_NUMERAI_SUBMISSIONS_ENABLED`) defaults to false. Even when true, `numerai_submit` refuses because no upload client exists; attempts are failed, audited runs.
- 2026-10-20 Numerai synthetic sample (`domains/numerai/fixtures/numerai_synthetic_sample.csv`, 14.8 kB) is generated by a script and checked byte-for-byte in unit tests. It is synthetic and is not Numerai data.
- 2026-11-20 M6 (ADR-0024): `OLH_BACKUP_KEY` is generated by `./olh init` and `./olh up` (32 random bytes, padded urlsafe base64) when missing. It must be stored apart from the backups; losing it makes archives unrestorable.
- 2026-11-20 M6 (ADR-0024): the `pg_dump` 17.11 client is copied from the pinned `postgres:17.11-bookworm` image into the API image. No new Python dependency: archives use `cryptography` (already locked).
- 2026-12-14 Security upgrades (ADR-0037): Python base images 3.13.16 → 3.13.18-slim-bookworm, nginx-unprivileged 1.31.7-alpine3.24, node 22.24.0-alpine3.24 (build stage); MLflow server and `mlflow-skinny` 3.18.1 (adds `python-multipart` 0.0.34, Apache-2.0, to the server image); react-router 8.5.4; lock upgrades for certifi, filelock, gitpython, opentelemetry, pyasn1, semver, setuptools; scanners pip-audit 2.10.1 and Grype 0.121.1 (both Apache-2.0, not shipped in any image).
- 2026-12-14 Third-party image patch updates (ADR-0037 scan): `postgres` 17.12-alpine (and the `pg_dump` client from 17.12-bookworm), `rustfs/rustfs` 1.0.7, `mysql` 8.4.13 (test fixture). Fixable high/critical findings: Postgres 75 → 0, RustFS 74 → 13, MySQL 58 → 21. Polaris stays on 1.8.0: 1.9 requires a manual JDBC schema v6 migration (follow-up).
- 2026-12-14 Polaris 1.8.0 → 1.9.1 (server and admin tool). Deployments bootstrapped by 1.8.0 are already on JDBC schema v6, which 1.9 requires (verified: bootstrap with 1.8.0, `version` = 6, then 1.9.1 starts, skips the bootstrapped realm and issues tokens). A deployment created before 1.8.0 must run the v6 migration from the Polaris relational-JDBC docs first. Grype fixable high/critical: 91 → 38 (server), 73 → 23 (admin tool).
- 2026-12-14 Pinned for tracing (ADR-0038): `opentelemetry-sdk` and `opentelemetry-exporter-otlp-proto-http` 1.46.1, `opentelemetry-instrumentation-{fastapi,httpx,requests}` 0.67b1 (all Apache-2.0; pull in `wrapt` 2.5.2, BSD-2-Clause); image `jaegertracing/jaeger:2.23.0` (Apache-2.0, opt-in `tracing` profile and e2e fixture).
- 2026-12-14 Pinned for PyTorch (ADR-0040): `torch` 2.15.0 (`+cpu` wheels from download.pytorch.org/whl/cpu on Linux/Windows; Apache-2.0/BSD family, incl. BSL-1.0 = Boost), new transitive sympy 1.14.0 (BSD-3-Clause), mpmath 1.3.0 (BSD-3-Clause), networkx 3.7 (BSD-3-Clause); CUDA builds from whl/cu132 at image build time only.
- 2026-12-14 Pinned for arm64 builds (ADR-0041): `docker/setup-qemu-action` v4.4.0 with `tonistiigi/binfmt:qemu-v10.2.3` (MIT / GPL-2.0 QEMU, CI only, not shipped).
- 2026-12-25 Pinned (ADR-0089): DuckDB 2.0.1 (MIT), FastAPI 0.168.3 (MIT), Dagster 1.13.35 with dagster-postgres 0.29.35 (Apache-2.0), Trino client 0.341.0 (Apache-2.0).
- 2026-12-26 Package round (1.17.0): Polaris 1.9.1 → 1.10.0 (same JDBC schema v6; upgrade and rollback tried on one database), Trino 483 → 484 (`launcher run` replaces `run-trino`, `fs.s3.enabled`), Ollama 0.40.26, MLflow 3.19.0 (server and client), and about 40 Python and web packages. Held back: marimo 0.25.1 (project rule), PyArrow 26 and PySpark client 4.1.3 (must match the Spark server), PyTorch 2.15 (CUDA wheels pinned with it), RustFS 1.0.7 (1.1 needs a test of going back), PostgreSQL 17 and MySQL 8.4 (major versions).
- 2026-12-26 RustFS stays at 1.0.7. 1.1.0 answers 403 instead of 404 when a key is missing and the credentials may list one prefix only, which is what Polaris hands out, so creating a file through PyIceberg fails. Found by `test_orphan_cleanup_removes_a_planted_file_and_keeps_referenced_ones`; reproduced on both versions with the same request.
