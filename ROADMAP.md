# Roadmap

Status legend: ✅ done (tested) · 🟡 in progress / partial · ⬜ not started

## M0 — Research and foundation ✅
- ✅ OSS comparison, licensing analysis, existing-project survey (`docs/research/`)
- ✅ ADRs 0001–0014
- ✅ Monorepo, uv workspace, Docker Compose foundation, backend + frontend skeleton, test framework
- ✅ CI on GitHub Actions: lint, unit, web, lite acceptance on pull requests; full profile and arm64 on demand (ADR-0042)
- ✅ Architecture diagrams: ARCHITECTURE.md (mermaid); further diagrams not planned

## M1 — Working lakehouse ✅
- ✅ RustFS object storage, Polaris catalog (JDBC/Postgres persistence), Iceberg tables
- ✅ DuckDB SQL over Polaris (vended credentials), time travel
- ✅ Bronze/Silver/Gold markets pipeline with validation, quarantine, upsert, incremental watermark
- ✅ Catalog + storage security tests that bypass the UI
- ✅ Unified UI: Home, Workspace (projects), Data Explorer, SQL editor, Pipelines, Compute, Settings
- ✅ Restart persistence + isolated backup/restore, run by `scripts/acceptance.sh` in CI
- ✅ Browser E2E (Playwright, `tests/browser`) in CI acceptance

## M2 — Data engineering workflow 🟡
Done: lite scheduler (cron, retries, backfills), Pandera contracts, dlt-based connectors, full
profile with Dagster executing the same pipeline plugins (schedules/retries/backfills stay in the
control plane, ADR-0017) and Marquez + OpenLineage HTTP export. Remaining below.

Done (ADR-0026): SQL models — dbt-style SELECT models per project with `{{ ref() }}`, DAG builds through the
`sql_models` pipeline, data tests before write, Iceberg full-refresh materialization, Transforms page
(`apps/api/tests/test_transform.py`, `tests/e2e/test_14_sql_models.py`, `tests/browser/test_transforms.py`).
Incremental models (append, or merge on a unique key; `{{ this }}` and `is_incremental()`) included.
Done (ADR-0027): table-change triggers (schedules with `watch_tables` fire on new snapshots, no self-loops).
Done (ADR-0031): file-arrival triggers (schedules with `watch_path` run once per new landing file, in order).
Done: MySQL sources tested end to end against MySQL 8.4 (`tests/e2e/test_21_mysql.py`).
Done (ADR-0034): dev/test/prod catalog environments (one Polaris catalog each), runs/schedules/SQL/Data Explorer
per environment, audited table promotion (admin-only into prod) (`tests/e2e/test_22_environments.py`).

## M3 — Unified analytics workspace 🟡
Trino 483 + Spark 4.1 against Polaris; cross-engine read/write compatibility tests; Marimo and
JupyterLab notebooks with platform SDK; dashboards (native charts + optional Superset 6.1);
table maintenance jobs (compaction, snapshot expiry).
Done (ADR-0018): Trino 483 + Spark 4.1 on Polaris in the full profile, Trino in the SQL service,
Spark Connect + batch jobs, cross-engine read/write tests (`tests/e2e/test_07_engines.py`).
Done (ADR-0019): Marimo notebooks per project (lite profile) behind platform auth on a separate notebook origin,
data access only through the API as the user, headless runs, Notebooks page (`tests/e2e/test_08_notebooks.py`,
`tests/browser/test_notebooks.py`). Done (ADR-0020): native dashboards (SQL/saved-query widgets, ECharts, typed
parameters bound by the engine, refresh with the viewer's role, result cache, optional cron refresh, Markets overview
template). Done (ADR-0021): `table_maintenance` pipeline (snapshot expiry, orphan cleanup, compaction with pyiceberg in
lite and Spark in full) and the Data Explorer Maintenance tab (`tests/e2e/test_09_dashboards_maintenance.py`,
`tests/browser/test_dashboards.py`). Remaining: JupyterLab/JupyterHub (with OIDC), Spark in notebooks, optional
Superset 6.1 integration.

## M4 — Machine learning 🟡
MLflow 3.x tracking/registry (Postgres + RustFS artefacts); training adapters (sklearn, LightGBM,
XGBoost, CatBoost, PyTorch); GPU detection + CUDA images; feature pipeline framework with
point-in-time retrieval; batch inference; deterministic reproducibility test.
Done (ADR-0022): MLflow 3.19.0 in both profiles (Postgres backend, artefacts proxied to the RustFS `mlflow/` prefix
with a prefix-scoped identity, UI on a separate ML origin behind platform auth: viewer reads, engineer writes);
`packages/ml` with `train_tabular` (sklearn linear, random forest, LightGBM, XGBoost, CatBoost; embargoed time split;
IC/RMSE/hit rate; Iceberg snapshot lineage; deterministic) and `batch_inference` (`@champion` →
`gld_ml.predictions_<model>`); point-in-time join helper with leakage tests; `/api/ml/*` with audited promotion; Models
page; `train-and-compare` notebook template; reproducibility test (`tests/e2e/test_10_ml.py`,
`tests/browser/test_models.py`). Done (ADR-0033): feature views and point-in-time training sets (`build_training_set`,
Features page). Done (ADR-0036): online model serving (`POST /api/ml/models/{name}/predict`, instances or
feature-table lookup as the caller, equal to batch inference; Models page "Try a model"). Done (ADR-0040): PyTorch
`pytorch-mlp` family (deterministic on CPU, no pickle), GPU detection on the Models page and `./olh gpu enable` (CUDA
torch build, GPU reservation). Remaining: an online feature store.

## M5 — Domain applications 🟡
Done (ADR-0023): Numerai Classic plugin (`domains/numerai`) on synthetic Numerai-shaped data: `numerai_medallion` (Bronze, Silver with quarantine and Pandera contract, per-era rank features in Gold), training and batch scoring through the M4 pipelines, and `numerai_submit` refused on every path (flag `OLH_NUMERAI_SUBMISSIONS_ENABLED` off by default; no upload client). Tests: `tests/e2e/test_11_domains.py`, `tests/browser/test_domains.py`, `domains/numerai/tests`. Accepted lite and full on 2026-10-20.
Remaining (follow-ups): Signals; Crypto (analytics only, no trading or wallet access); markets research beyond the reference pipeline.

## M6 — Governance and operations 🟡
Part 1 (ADR-0024) done: service accounts and API tokens (hashed, role-capped, expiring, revocable, audited); a TLS
front door with a local CA on every browser origin (HSTS, TLS 1.2+); scheduled encrypted platform backups (the
`platform_backup` pipeline, AES-256-GCM, admin-only download, isolated restore); supply-chain checks
(`scripts/supply-chain.sh`: CycloneDX SBOM of the locked environment, licence policy, secret scan against a reviewed
baseline). Tests: `tests/e2e/test_12_governance.py`, `apps/api/tests/test_tokens.py`, `apps/api/tests/test_backup.py`.
Done (ADR-0028): Prometheus metrics endpoint and a bundled Prometheus with starter alerts (full profile).
Done (ADR-0032): OIDC single sign-on (Keycloak tested), roles from provider groups, just-in-time accounts.
Done (ADR-0035): per-user Polaris principals for interactive catalog access (`tests/e2e/test_23_principals.py`).
Done (ADR-0037): vulnerability scanning of the Python and web locks and of every image (CI and before release).
Done (ADR-0038): OpenTelemetry traces (API, DuckDB, pipelines, Polaris) with opt-in Jaeger (`tests/e2e/test_24_tracing.py`).
Done (ADR-0039): SCIM 2.0 provisioning and single logout (sign out everywhere, RP-initiated and back-channel logout;
`tests/e2e/test_25_scim_logout.py`).
Done: recovery runbook `docs/runbook.md` (symptom-first procedures; `openlakehouse-api reset-password`; checked by
`apps/api/tests/test_runbook.py`). Remaining (part 2): Grafana dashboards (opt-in, AGPL caveat).

## M7 — AI-native 🟡
Done (ADR-0025): MCP server at `/api/mcp` (Streamable HTTP, API-token auth, role-filtered read-only tools on the reader
catalog, audited; client setup in docs/mcp.md). Tests: `apps/api/tests/test_mcp.py`, `tests/e2e/test_13_mcp.py`.
Done (ADR-0030): workspace assistant in the SQL editor (Ask): NL→SQL and query explanations through any
OpenAI-compatible endpoint, opt-in Ollama (`./olh assistant enable`); schemas only, never rows; suggestions checked
and never executed. Tests: `apps/api/tests/test_assistant.py`, `tests/e2e/test_17_assistant.py`,
`tests/browser/test_assistant.py`, optional real-model `apps/api/tests/test_assistant_model.py`.
Done: MCP resources (`olh://` catalog metadata) and prompts (`explore_table`, `answer_with_sql`); tests in
`apps/api/tests/test_mcp.py` and `tests/e2e/test_13_mcp.py`.
Remaining: GPU scheduling for the model server (multi-turn chat, retrieval and OAuth for MCP clients are done in M9).

## M8 — Open-source release ✅
Done (ADR-0029): contributor guide, code of conduct, security policy, changelog, issue and PR templates, tag-driven
release workflow publishing versioned images to GHCR with SBOM and provenance, `OLH_IMAGE_PREFIX` to deploy them
(docs/releasing.md). Tests: `apps/api/tests/test_release.py`.
Done (ADR-0041): multi-platform images (linux/amd64 + linux/arm64), each platform scanned; CI builds every image
for arm64 and smoke-tests the api image (`arm64-images` job).
1.0.0 prepared and verified on both profiles (2026-12-15), never tagged; 1.1.0 is published by the release
workflow's manual dispatch (it creates the tag). The repository is public (ADR-0043). Each release passes the full
acceptance run first and carries its report (ADR-0093).

## M9 — Agentic and AI-native, on current open models (top priority) 🟡
Standing rule: always the latest state-of-the-art open-source tools and open-weight models, free first, local and
cloud (docs/ai-models.md).
Done (ADR-0044): provider chain, local first then opted-in free cloud tiers with fallback; local tiers by host RAM;
reasoning off locally. Tests: `apps/api/tests/test_llm.py`, `test_assistant_cli.py`, real-model `test_assistant_model.py`.
Done (ADR-0045): workspace agent on the Assistant page: multi-turn, role-filtered read-only MCP tools as the user,
proposals (query, pipeline run) the user approves, rows only to a local model. Tests: `test_agent.py`,
`tests/e2e/test_17_assistant.py`, `tests/browser/test_assistant.py`, `Agent.test.tsx`, real-model `test_agent_model.py`.
Done (ADR-0046): AI-drafted table and column descriptions on the Schema tab, saved by engineers. Tests:
`test_describe.py`, e2e `test_describe_drafts_from_metadata_and_engineer_saves_it`, `SchemaDocs.test.tsx`.
Done (ADR-0047): agent turns stream their tool steps and are saved per user. Tests: `test_agent.py`, e2e
`test_agent_stream_shows_steps_and_saves_the_conversation`, `Agent.test.tsx`.
Done: agent tools `get_run` (steps, error, last log lines) and `profile_table` (analysts; local model only), and
"Ask the assistant why" on failed runs. Tests: `test_mcp.py`, `test_agent.py`, e2e `test_13_mcp.py`, `Agent.test.tsx`.
Next, in order:
Done (ADR-0048): AI-drafted data tests for SQL models ("Suggest tests" in the model editor). Tests:
`test_suggest_tests.py`, e2e `test_model_tests_are_drafted_from_metadata_and_validated`, `Transforms.test.tsx`.
Done (ADR-0049): semantic catalog search with a local embedding model (global search, MCP `find_tables`). Tests:
`test_semantic.py`, real-model `test_semantic_model.py`, e2e `test_semantic_search_finds_tables_by_meaning`.
Done (ADR-0051): OAuth 2.1 sign-in for MCP clients (discovery, Client ID Metadata Documents and registration, PKCE,
consent page, resource-bound tokens, Connected apps). Tests: `test_oauth.py`, e2e `test_13_mcp.py`,
`OAuthAuthorize.test.tsx`, `ConnectedApps.test.tsx`.
Done (ADR-0052): opt-in MCP write tools that only file requests the user approves on the Assistant page. Tests:
`test_actions.py`, e2e `test_13_mcp.py`, `AppRequests.test.tsx`.
Done (ADR-0053): MCP protocol revision 2026-07-28 (stateless requests, `server/discover`, routing headers) beside the
older revisions. Tests: `test_mcp.py`, e2e `test_13_mcp.py`.
Done (ADR-0054): agents request cron schedules and SQL model data tests; `list_models`. Tests: `test_actions.py`,
e2e `test_13_mcp.py`, `AppRequests.test.tsx`.
Done (ADR-0055): agent evaluations (`./olh assistant eval`). Tests: `test_evals.py`.
Done (ADR-0056): "always allow" rules for exact pipeline runs from one app connection. Tests: `test_actions.py`.
Done (ADR-0057): agent memory of notes the user confirms. Tests: `test_agent_memory.py`, `Agent.test.tsx`.
Done (ADR-0058): the agent drafts SQL models that an engineer creates. Tests: `test_agent_models.py`, `Agent.test.tsx`.
Done (ADR-0059): the agent drafts dashboards that the user creates. Tests: `test_agent_dashboards.py`, `Agent.test.tsx`.
Done (ADR-0060): connected AI tools request SQL models and dashboards. Tests: `test_actions.py`, e2e `test_13_mcp.py`,
`AppRequests.test.tsx`.
Done (ADR-0061): the agent proposes edits to SQL models as a diff. Tests: `test_agent_models.py`, `Agent.test.tsx`.
Done (ADR-0062): the agent proposes adding and changing dashboard widgets. Tests: `test_agent_dashboards.py`,
`Agent.test.tsx`.
Done (ADR-0063): the local model is warmed when the Assistant page opens. Tests: `test_agent_warm.py`, `Agent.test.tsx`.
Done (ADR-0064): 20 agent eval cases with three wordings each. Tests: `test_evals.py`.
Done (ADR-0065): the agent proposes schedules, data tests and table descriptions. Tests: `test_agent_changes.py`,
`Agent.test.tsx`.
Done (ADR-0066): data quality issues across tables, for people and agents. Tests: `test_quality_issues.py`,
`QualityIssues.test.tsx`.
Done (ADR-0067): numbers in answers are compared with what was looked up. Tests: `test_grounding.py`, `Agent.test.tsx`.
Done (ADR-0068): what uses a table or column, for people and agents. Tests: `test_usage.py`, `test_agent_models.py`,
`TableUses.test.tsx`.
Done (ADR-0069): questions the assistant answers on a schedule. Tests: `test_agent_tasks.py`, `ScheduledQuestions.test.tsx`.
Done (ADR-0070): scheduled answers on the home page, and schedules the assistant proposes. Tests: `test_agent_tasks.py`,
`ScheduledAnswers.test.tsx`, `Agent.test.tsx`.
Done (ADR-0071): failed runs explained without asking. Tests: `test_failures.py`, `RunDetail.test.tsx`, e2e `test_04`.
Done (ADR-0072): failing pipelines in one list. Tests: `test_failing_pipelines.py`, `FailingPipelines.test.tsx`.
Done (ADR-0073): fixes for failed SQL models. Tests: `test_agent_models.py`, `RunDetail.test.tsx`.
Done (ADR-0096): the assistant suggests metrics for a table. Tests: `test_metric_defs.py`, `Metrics.test.tsx`, e2e `test_17`.
Done (ADR-0137): policy rates and inflation from the Bank for International Settlements. Tests: `domains/centralbanks/tests`, e2e `test_44`, weekly `live-data.yml`.
Done (ADR-0151): the assistant notices queries that leave out the period or sort the wrong way. Tests: `apps/api/tests/test_asked.py`, `test_evals.py`, `test_agent.py`.
Done (ADR-0153): contracts of the US government by agency, industry, company, state and country. Tests: `domains/contracts/tests`, e2e `test_49`, weekly `live-data.yml`.
Done (ADR-0156): complaints about banks and lenders by company, product, problem and state. Tests: `domains/complaints/tests`, e2e `test_51`, weekly `live-data.yml`.
Done (ADR-0158): US hedge funds by strategy, repo rates by day and money market funds. Tests: `domains/funding/tests`, e2e `test_52`, weekly `live-data.yml`.
Done (ADR-0159): large economies by month and quarter, and the forecasts of the OECD. Tests: `domains/economies/tests`, e2e `test_53`, weekly `live-data.yml`.
Done (ADR-0160): what is new in the data, the most unusual first. Tests: `apps/api/tests/test_news.py`, `News.test.tsx`, `test_evals.py`, e2e `test_42`.
Done (ADR-0161): storms and their damage in the USA by county, and earthquakes worldwide. Tests: `domains/hazards/tests`, e2e `test_54`, weekly `live-data.yml`.
Done (ADR-0162): people, income, output and house prices of US counties. Tests: `domains/counties/tests`, e2e `test_55`, weekly `live-data.yml`.
Done (ADR-0163): CO2 and greenhouse gases of every country since 1750. Tests: `domains/emissions/tests`, e2e `test_56`, weekly `live-data.yml`.
Done (ADR-0164): what the currencies of the world are worth. Tests: `domains/centralbanks/tests/test_currencies.py`, e2e `test_57`, weekly `live-data.yml`.
Done (ADR-0165): forecast any series, not only metrics. Tests: `apps/api/tests/test_series_forecast.py`, `test_evals.py`, `SeriesForecast.test.tsx`, e2e `test_58`.
Done (ADR-0166): grants of the US government by state, agency, programme and recipient. Tests: `domains/contracts/tests/test_grants.py`, e2e `test_59`, weekly `live-data.yml`.
Done (ADR-0167): the assistant notices figures of a period that is not published in whole. Tests: `apps/api/tests/test_asked.py`, `test_evals.py`.
Done (ADR-0168): what households, companies and governments of 43 countries owe. Tests: `domains/centralbanks/tests/test_credit.py`, e2e `test_60`, weekly `live-data.yml`.
Done (ADR-0169): sums that the assistant works out itself are worked out again. Tests: `apps/api/tests/test_grounding.py`.
Done (ADR-0170): an alert for the wrong direction is sent back. Tests: `apps/api/tests/test_metric_alerts.py`.
Done (ADR-0171): every flight inside the USA, one row each. Tests: `domains/flights/tests`, e2e `test_61`, weekly `live-data.yml`.
Done (ADR-0172): every small business loan that the US government backed since 1991, and how it ended. Tests: `domains/loans/tests`, e2e `test_62`, weekly `live-data.yml`.
Done (ADR-0175): what Medicare and Medicaid spend on each drug, and on care in each county. Tests: `domains/medicare/tests`, e2e `test_64`, weekly `live-data.yml`.
Done (ADR-0176): the money in US election campaigns, by candidate, PAC, race and party. Tests: `domains/elections/tests`, e2e `test_65`, weekly `live-data.yml`.
Done (ADR-0181): deadly crashes on US roads and vehicle recalls. Tests: `domains/roads/tests`, e2e `test_66`, weekly `live-data.yml`.
Done (ADR-0184): air quality in the USA with its measuring stations. Tests: `domains/air/tests`, e2e `test_68`, weekly `live-data.yml`.
Done (ADR-0186): moves and incomes in the USA from tax returns. Tests: `domains/moves/tests`, e2e `test_69`, weekly `live-data.yml`.
Done (ADR-0187): colleges in the USA and what graduates earn. Tests: `domains/colleges/tests`, e2e `test_70`, weekly `live-data.yml`.
Done (ADR-0188): a profile of every US county across domains. Tests: `domains/places/tests`, e2e `test_71`.
Done (ADR-0189): health of US counties, causes of death and drug overdoses. Tests: `domains/health/tests`, e2e `test_72`, weekly `live-data.yml`.
Done (ADR-0190): the assistant notices rows that do not say what they are about. Tests: `apps/api/tests/test_asked.py`, `test_evals.py`.
Done (ADR-0191): the assistant gets the names of the codes in a result. Tests: `apps/api/tests/test_asked.py`, `test_evals.py`.
Done (ADR-0192): maps of the counties of the USA. Tests: `apps/web/src/lib/worldMap.test.ts`, e2e `test_71`.
Done (ADR-0193): rules and executive orders of the US government. Tests: `domains/regulations/tests`, e2e `test_73`, weekly `live-data.yml`.
Done (ADR-0194): AI models, chips and data centers. Tests: `domains/aimodels/tests`, e2e `test_74`, weekly `live-data.yml`.
Done (ADR-0154, ADR-0155): fund holdings and trading activity from the SEC. Tests: `domains/filings/tests`, e2e `test_50`.
Done (ADR-0195): trades of insiders from the SEC. Tests: `domains/filings/tests/test_insiders.py`, e2e `test_50`.
Done (ADR-0196): private offerings from the SEC. Tests: `domains/filings/tests/test_offerings.py`, e2e `test_50`.
Done (ADR-0198): a profile of every US listed company. Tests: `domains/filings/tests/test_company_profiles.py`, e2e `test_75`.
Done (ADR-0205): the last year is counted from the end of the data. Tests: `apps/api/tests/test_asked.py`, `test_evals.py`.
Done (ADR-0208): figures are added up and not counted. Tests: `apps/api/tests/test_asked.py`, `test_evals.py`.
Done (ADR-0209): the county profiles know the climate. Tests: `domains/places/tests/test_places_profiles.py`, `tests/e2e/test_71_county_profiles.py`.
Done (ADR-0210): businesses, jobs and wages of every US county by industry. Tests: `domains/businesses/tests/test_businesses.py`, `tests/e2e/test_81_businesses.py`.
Done (ADR-0211): new homes in every US county and state. Tests: `domains/homes/tests/test_homes.py`, `tests/e2e/test_82_new_homes.py`.
Done (ADR-0212): every nonprofit of the USA. Tests: `domains/nonprofits/tests/test_nonprofits.py`, `tests/e2e/test_83_nonprofits.py`.
Done (ADR-0213): international football with a measured forecast. Tests: `domains/football/tests/test_football.py`, `tests/e2e/test_84_football.py`.
Done (ADR-0214): descriptions of tables follow the version. Tests: `apps/api/tests/test_table_descriptions.py`.
Done (ADR-0215): war and organized violence. Tests: `domains/conflicts/tests/test_conflicts.py`, `tests/e2e/test_85_conflicts.py`.
Done (ADR-0217): refugees and asylum. Tests: `domains/refugees/tests/test_refugees.py`, `tests/e2e/test_86_refugees.py`.
Done (ADR-0231): sums that count a row many times, because a join repeats it. Tests: `apps/api/tests/test_repeats.py`.
Done (ADR-0232): how Americans live, by state, city and county. Tests: `domains/households/tests/test_households.py`, `tests/e2e/test_88_households.py`.
Done (ADR-0235): a profile of every US state across domains. Tests: `domains/places/tests/test_state_profiles.py`, e2e `test_89`.
Done (ADR-0238): how the planet changes. Tests: `domains/planet/tests/test_planet.py`, e2e `test_90`, weekly `live-data.yml`.
Done (ADR-0240): population of the world to 2100. Tests: `domains/population/tests/test_population.py`, e2e `test_91`, weekly `live-data.yml`.
Done (ADR-0241): rocket launches, launch sites, satellites and debris. Tests: `domains/space/tests/test_space.py`, e2e `test_92`, weekly `live-data.yml`.
Done (ADR-0244): who owns the wealth of the USA. Tests: `domains/wealth/tests/test_wealth.py`, e2e `test_93`, weekly `live-data.yml`.
Done (ADR-0247): who enters the USA by land. Tests: `domains/borders/tests/test_borders.py`, e2e `test_94`, weekly `live-data.yml`.
Done (ADR-0248): hurricanes, their tracks and landfalls. Tests: `domains/hurricanes/tests/test_hurricanes.py`, e2e `test_95`, weekly `live-data.yml`.
Done (ADR-0250): what is in food. Tests: `domains/foods/tests/test_foods.py`, e2e `test_96`, weekly `live-data.yml`.
Done (ADR-0251): the daily money of the US government. Tests: `domains/debt/tests/test_government_cash.py`, e2e `test_97`, weekly `live-data.yml`.
Done (ADR-0252): an answer that leaves out the newest years of its own result is sent back once. Tests: `apps/api/tests/test_asked.py`, `test_agent_looks.py`.
Done (ADR-0253): occupations, and where AI and robots are used in them. Tests: `domains/occupations/tests/test_occupations.py`, e2e `test_98`, weekly `live-data.yml`.
Done (ADR-0254, ADR-0255): the list of all real data and the new README; what the assistant sends to a model. Tests: `test_data_catalog.py`, `test_agent.py`, `test_assistant.py`, `Agent.test.tsx`.Done (ADR-0233): the assistant answers both halves of a question. Tests: `apps/api/tests/test_agent.py`.
Done (ADR-0257): US mortgages by year, state, group and lender. Tests: `domains/mortgages/tests/test_mortgages.py`, e2e `test_99`, weekly `live-data.yml`.
Done (ADR-0258): online feature store, `publish_features` and `lookup.online`. Tests: `packages/ml/tests/test_online.py`, `test_features.py`, `Features.test.tsx`, e2e `test_20_features.py`.
Done (ADR-0259): `market_stress_medallion`, the OFR Financial Stress Index by day and year, with a dashboard. Tests: `domains/funding/tests/test_market_stress.py`, `live.py`, e2e `test_52_funding.py`.
Done (ADR-0262): `exoplanets_medallion`, every confirmed planet around another star from the NASA Exoplanet Archive, with a dashboard. Tests: `domains/space/tests/test_exoplanets.py`, `live.py`, e2e `test_92_space.py`.
Done (ADR-0256): falls written as rises in answers, shorter numbers for the model. Tests: `test_grounding.py`.Done (ADR-0230): a local model that stopped is asked once more. Tests: `apps/api/tests/test_llm.py`.
Done (ADR-0229): tables found by meaning and by words, also without an embedding model. Tests: `apps/api/tests/test_semantic.py`.
Done (ADR-0228): what medicines cost US pharmacies. Tests: `domains/medicines/tests/test_medicines.py`, `tests/e2e/test_87_medicines.py`.
Done (ADR-0206): pages about all tables stay fast with hundreds of them. Tests: `apps/api/tests/test_outline.py`, e2e `test_26`.
Done (ADR-0204): publicly known security flaws and attacks. Tests: `domains/vulnerabilities/tests/test_vulnerabilities.py`, e2e `test_79`.
Done (ADR-0207): the climate of every US county since 1895. Tests: `domains/climate/tests/test_climate.py`, e2e `test_80`.
Done (ADR-0203): a profile of every country across domains. Tests: `domains/places/tests/test_country_profiles.py`, e2e `test_78`.
Done (ADR-0202): people outside the platform are told about failed runs and alerts. Tests: `apps/api/tests/test_notify.py`, e2e `test_77`.
Done (ADR-0201): the whole corrected query for the assistant. Tests: `apps/api/tests/test_asked.py`.
Done (ADR-0200): new, changed and deleted rows of a PostgreSQL table. Tests: `test_connectors_changes.py`, e2e `test_76`.
Done (ADR-0199): the assistant keeps kinds of rows apart and ranks all, not a few it thought of. Tests: `apps/api/tests/test_asked.py`.
Done (ADR-0185): places join by distance, for people and the assistant. Tests: `apps/api/tests/test_places.py`, e2e `test_68`, `test_07`.
Done (ADR-0182): rebuild a lost catalog from the storage. Tests: `test_rebuild_catalog.py`, last step of `scripts/acceptance.sh`.
Done (ADR-0183): models that choose one of several labels. Tests: `packages/ml/tests/test_categories.py`, e2e `test_67`.
Done (ADR-0177): an open foundation model for tables. Tests: `packages/ml/tests/test_foundation.py`, weekly `packages/ml/tests/live.py`.
Done (ADR-0178): the platform picks the kind of model. Tests: `packages/ml/tests/test_choose.py`, e2e `test_63`.
Done (ADR-0179): models are checked on new rows. Tests: `packages/ml/tests/test_monitoring.py`, e2e `test_63`.
Done (ADR-0180): the assistant asks trained models about one case. Tests: `apps/api/tests/test_ask_model.py`, `AskModel.test.tsx`, e2e `test_63`.
Done (ADR-0173): models that answer yes or no, from text and numbers. Tests: `packages/ml/tests/test_tabular.py`, e2e `test_63`.
Done (ADR-0174): ask the assistant for a model in plain words. Tests: `apps/api/tests/test_train_plan.py`, `test_evals.py` (`train_model`).
Done (ADR-0157): the assistant notices figures of a whole year that are added up over months. Tests: `apps/api/tests/test_asked.py`.
Done (ADR-0152): open interest of every coin on Hyperliquid by day, and its funding rate at Binance and Bybit. Tests: `domains/crypto/tests/test_crypto.py`, `tests/e2e/test_34_crypto.py`.
Done (ADR-0150): the budget and the cash of the US government. Tests: `domains/debt/tests/test_budget.py`, e2e `test_48`, weekly `live-data.yml`.
Done (ADR-0149): investments, dividends, buybacks, cash and debt of US companies. Tests: `domains/filings/tests`, e2e `test_33`.
Done (ADR-0148): filings and events of the largest US companies from the SEC. Tests: `domains/filings/tests`, e2e `test_33`.
Done (ADR-0147): auctions of US government debt. Tests: `domains/debt/tests`, e2e `test_40`, weekly `live-data.yml`.
Done (ADR-0146): who abroad holds US debt, American stocks and bonds, from the US Treasury. Tests: `domains/holdings/tests`, e2e `test_47`, weekly `live-data.yml`.
Done (ADR-0145): maps of points with coordinates. Tests: `worldMap.test.ts`, `Dashboards.test.tsx`, `test_agent_dashboards.py`.
Done (ADR-0144): house prices of 57 countries with their policy rates. Tests: `domains/centralbanks/tests`, e2e `test_44`, weekly `live-data.yml`.
Done (ADR-0143): US house prices by state and city from the FHFA. Tests: `domains/housing/tests`, e2e `test_46`, weekly `live-data.yml`.
Done (ADR-0142): maps of the states of the USA. Tests: `worldMap.test.ts`, `Dashboards.test.tsx`, `test_agent_dashboards.py`.
Done (ADR-0140): banks of the United States and their failures from the FDIC. Tests: `domains/banks/tests`, e2e `test_45`, weekly `live-data.yml`.
Done (ADR-0135): electricity of every country from Ember. Tests: `domains/electricity/tests`, e2e `test_43`, weekly `live-data.yml`.
Done (ADR-0134): tables say how they join. Tests: `test_joins.py`, `TableJoins.test.tsx`, e2e `test_42_joins.py`.
Done (ADR-0133): maps of countries on dashboards. Tests: `worldMap.test.ts`, `Dashboards.test.tsx`, browser `test_real_data.py`.
Done (ADR-0132): European economies by month from Eurostat. Tests: `domains/europe/tests`, e2e `test_41`, weekly `live-data.yml`.
Done (ADR-0131): what the interest on the US national debt costs by month. Tests: `domains/debt/tests`, e2e `test_40`, weekly `live-data.yml`.
Done (ADR-0130): quarterly figures of US companies. Tests: `domains/filings/tests`, e2e `test_33`.
Done (ADR-0129): one click keeps real data up to date. Tests: `test_loadable.py`, `RealData.test.tsx`, e2e `test_40`.
Done (ADR-0128): a list of all real data to load with one click. Tests: `test_loadable.py`, `RealData.test.tsx`, browser `test_real_data.py`.
Done (ADR-0127): the US national debt. Tests: `domains/debt/tests`, e2e `test_40`, weekly `live-data.yml`.
Done (ADR-0126): interest rates of the euro area next to the US. Tests: `domains/yields/tests`, e2e `test_38`, weekly `live-data.yml`.
Done (ADR-0125): countries of the world as a location dimension. Tests: `domains/countries/tests`, e2e `test_39`, weekly `live-data.yml`.
Done (ADR-0124): the assistant offers to load data that is missing. Tests: `test_loadable.py`, `test_evals.py`.
Done (ADR-0123): interest rates of US government bonds. Tests: `domains/yields/tests`, e2e `test_38`, weekly `live-data.yml`.
Done (ADR-0122): farm goods by country from the USDA. Tests: `domains/agriculture/tests`, e2e `test_37`, weekly `live-data.yml`.
Done (ADR-0121): commodity prices from the World Bank. Tests: `domains/commodities/tests`, e2e `test_36`, weekly `live-data.yml`.
Done (ADR-0120): who holds US futures, from the CFTC. Tests: `domains/positions/tests`, e2e `test_35`, weekly `live-data.yml`.
Done (ADR-0119): Numerai's real tournament data, downloaded by each installation. Tests: `domains/numerai/tests`, e2e `test_11`.
Done (ADR-0118): daily prices and funding of crypto futures. Tests: `domains/crypto/tests`, e2e `test_34`, weekly `live-data.yml`.
Done (ADR-0117): real yearly figures of US companies from the SEC. Tests: `domains/filings/tests`, e2e `test_33`, weekly `live-data.yml`.
Done (ADR-0116): real exchange rates instead of generated market prices. Tests: `domains/markets/tests`, e2e `test_01`, weekly `live-data.yml`.
Done (ADR-0115): real daily weather with a location dimension in Gold. Tests: `domains/weather/tests`, e2e `test_32`, weekly `live-data.yml`.
Done (ADR-0114): share a restricted schema with a group. Tests: `test_schema_group_shares.py`, `RestrictedSchemas.test.tsx`, e2e `test_25`.
Done (ADR-0113): checked answers. Tests: `test_checked_queries.py`, `CheckedAnswer.test.tsx`, e2e `test_17`.
Done (ADR-0112): ask from the Home page. Tests: `HomeAsk.test.tsx`, `Agent.test.tsx`, browser `test_assistant.py`.
Done (ADR-0111): goals on metrics. Tests: `test_metric_goals.py`, `MetricGoal.test.tsx`, e2e `test_29`.
Done (ADR-0110): share a restricted schema with people. Tests: `test_schema_shares.py`, `RestrictedSchemas.test.tsx`, e2e `test_26`.
Done (ADR-0109): forecasts of metrics. Tests: `test_metric_forecast.py`, `MetricForecast.test.tsx`, e2e `test_29`.
Done (ADR-0108): review of all metrics. Tests: `test_metric_review.py`, `MetricReview.test.tsx`, e2e `test_29`.
Done (ADR-0107): alerts for unusual values. Tests: `test_metric_alerts.py`, `MetricAlerts.test.tsx`, e2e `test_29`.
Done (ADR-0106): the assistant proposes alerts on metrics. Tests: `test_metric_alerts.py`, `Agent.test.tsx`.
Done (ADR-0105): alerts say which groups made the difference. Tests: `test_metric_alerts.py`, `MetricAlerts.test.tsx`, e2e `test_29`.
Done (ADR-0104): which groups made a metric change. Tests: `test_metric_changes.py`, `MetricWhy.test.tsx`, e2e `test_29`.
Done (ADR-0103): metrics split by columns of other tables. Tests: `test_metric_defs.py`, `Metrics.test.tsx`, e2e `test_29`.
Done (ADR-0102): files loaded by asking the assistant. Tests: `test_load_files.py`, `Agent.test.tsx`, e2e `test_31`.
Done (ADR-0101): scans and pictures read by a local model. Tests: `test_connectors_documents.py`, `test_llm.py`, e2e `test_31`.
Done (ADR-0100): documents as rows, so that the assistant answers from them. Tests: `test_connectors_documents.py`, e2e `test_31`.
Done (ADR-0099): rows found by meaning. Tests: `test_ai_columns.py`, `RowSearch.test.tsx`, e2e `test_30`.
Done (ADR-0098): AI columns, text read row by row by the local model. Tests: `test_ai_columns.py`, `AiColumns.test.tsx`, e2e `test_30`.
Done (ADR-0097): alerts on metrics. Tests: `test_metric_alerts.py`, `MetricAlerts.test.tsx`, e2e `test_29`.
Done (ADR-0096): metrics defined once, for people, dashboards, the assistant and connected apps. Tests: `test_metric_defs.py`,
`test_evals.py`, `Metrics.test.tsx`, e2e `test_29`.
Done (ADR-0092): build what a change touched. Tests: `test_transform.py`, `test_project_changes.py`, `Agent.test.tsx`, e2e `test_13`.
Done (ADR-0091): the assistant drafts notebooks. Tests: `test_agent_notebooks.py`, `test_evals.py`, `Agent.test.tsx`.
Done (ADR-0090): connected coding agents work on a project as files. Tests: `test_project_changes.py`, `AppRequests.test.tsx`, e2e `test_13`.
Done (ADR-0089): DuckDB 2.0. Tests: `test_sql_guard.py`, the whole suite.
Done (ADR-0088): history and undo for notebooks, notebooks in the project files. Tests: `test_notebooks.py`, `Notebooks.test.tsx`,
e2e `test_27`.
Done (ADR-0087): projects as text files for Git. Tests: `test_project_files.py`, `test_project_folder.py`, `ProjectFiles.test.tsx`,
e2e `test_27`.
Done (ADR-0086): schemas only engineers and admins can read. Tests: `test_restricted.py`, `RestrictedSchemas.test.tsx`, e2e `test_26`.
Done (ADR-0085): firm follow-ups on clear requests. Tests: `test_agent.py`, `test_evals.py`.
Done (ADR-0084): history and undo for SQL models and dashboards. Tests: `test_versions.py`, `History.test.tsx`, e2e `test_14`.
Done (ADR-0083): totals without their group, column text in a table comment, pipelines mistaken for tables. Tests: `test_evals.py`.
Done (ADR-0082): usage lookups say what they do not know. Tests: `test_evals.py`.
Done (ADR-0081): no claims of changes without a proposal. Tests: `test_agent.py`, `test_agent_dashboards.py`.
Done (ADR-0080): the agent knows today's date. Tests: `test_agent_warm.py`.
Done (ADR-0079): simpler widget drafts, role limits in the instructions. Tests: `test_agent_dashboards.py`, `test_agent_warm.py`.
Done (ADR-0078): common slips of small models are caught. Tests: `test_agent.py`, `test_evals.py`.
Done (ADR-0077): queries in answers get a card. Tests: `test_agent.py`, `test_evals.py`.
Done (ADR-0076): instructions only for the tools offered. Tests: `test_agent_warm.py`.
Done (ADR-0075): agent evaluations on free GitHub runners. Tests: `test_model_eval.py`, `test_evals.py`.
Done (ADR-0074): connected apps request edits to SQL models. Tests: `test_actions.py`, `AppRequests.test.tsx`, e2e `test_13`.
1. Record eval scores per tier (needs a host with more memory for medium and large). `mimo-v2.6:9b` was compared with the
   small tier on 2026-12-22 and is no better, so the tier stays.
