# Progress log

Resume point for humans and agents. Newest first. Only list things as verified when a test or
command output proves them.

## Current state (2026-12-18)

AI-native, step 1 (ADR-0044): `openlakehouse.llm` provider chain (local first, opted-in free cloud tiers on open
models, fallback on failure), local tiers by host RAM in `./olh assistant`, reasoning off locally, Ollama 0.40.24.
Real-model test: `bonsai-2:9b` on CPU 3 of 3 correct (85 s).
AI-native, step 2 (ADR-0045): workspace agent (Assistant page, `POST /api/assistant/agent`): MCP tools as the user,
proposals only, rows local-only. Real model: `bonsai-2:9b` on CPU found, described and queried a table and answered
correctly (6 tool calls, ~145 s).
AI-native, step 3 (ADR-0046): AI-drafted table and column descriptions (`POST /api/assistant/describe`, metadata
only) saved by engineers (`PUT /api/catalog/tables/{ns}/{table}/docs`, one metadata commit).
AI-native, step 4 (ADR-0047): agent tool steps stream as server-sent events; turns are saved to per-user
conversations (migration `c8e2a4f6b0d1`). Step 5: MCP/agent tools `get_run` and `profile_table`; failed runs link
to the Assistant. Step 6 (ADR-0048): AI-drafted, validated data tests for SQL models.
Step 7 (ADR-0049): semantic catalog search with local `qwen3-embedding:0.6b` (real-model test passed on CPU).
Step 8a (ADR-0051): OAuth 2.1 sign-in for MCP clients (workspace is the authorization server; consent page
`/oauth/authorize`; Settings > Connected apps; migration `d1f3a5c7e9b2`). `test_oauth.py` (32), e2e
`test_oauth_sign_in_for_mcp_clients`, `OAuthAuthorize.test.tsx`, `ConnectedApps.test.tsx`.
Step 8b (ADR-0052): opt-in MCP write tools that only file requests (`request_pipeline_run`, `request_table_docs`,
`get_request`; scope `mcp:write`), approved on the Assistant page (migration `e3a5c7e9b1d4`). `test_actions.py` (10),
e2e `test_write_tools_only_request_and_the_user_approves` (acceptance sets `OLH_MCP_WRITE_TOOLS=true`),
`AppRequests.test.tsx`.
Step 9 (ADR-0053): MCP protocol revision 2026-07-28 beside the older revisions (stateless `_meta` requests,
`server/discover`, routing headers checked, cache hints). `test_mcp.py` (+14), e2e `test_stateless_protocol_2026_07_28`.
Step 10 (ADR-0054): agents can also request cron schedules (`request_schedule`) and SQL model data tests
(`request_model_tests`), plus read tool `list_models`. `test_actions.py` (+13), e2e schedule request in
`test_write_tools_only_request_and_the_user_approves`, `AppRequests.test.tsx`.
Step 11 (ADR-0055): agent evaluations, `./olh assistant eval` (7 cases on an in-memory lake). `test_evals.py` (11).
Real run 2026-12-18, `bonsai-2:9b` on sandbox CPU (4 cores, 16k context): 7/7 after a checker fix (the first run
scored 6/7 because the check missed the answer "$14.50"; numbers are now compared as numbers), 906 s total.
Step 12 (ADR-0056): "always allow" rules for exact pipeline runs from one app connection (migration `f5b7d9a1c3e6`,
6 per hour per rule, Settings > Connected apps). `test_actions.py` (+4), `AppRequests.test.tsx`, `ConnectedApps.test.tsx`.
Step 13 (ADR-0057): agent memory, with notes the user confirms (`propose_memory`, migration `a7c9e1b3d5f7`) and a new eval case
`remember` (bonsai-2:9b on CPU passes `remember` and `injection`). `test_agent_memory.py` (3), `test_evals.py` (13),
`Agent.test.tsx`.
Step 14 (ADR-0058): the agent drafts SQL models (`propose_model`, engineers only, checked like the create route);
the engineer clicks Create model. New eval case `draft_model`. Real run 2026-12-18, bonsai-2:9b on CPU: `draft_model` PASS
(list_models, run_sql, propose_model; 426 s). `test_agent_models.py` (2), `test_evals.py` (+2), `Agent.test.tsx`.
Step 15 (ADR-0059): the agent drafts dashboards (`propose_dashboard`, analysts and above, every widget query run and its
chart fields checked); the user clicks Create dashboard. New eval case `draft_dashboard`. `test_agent_dashboards.py` (3),
`test_evals.py`, `Agent.test.tsx`.
Step 16 (ADR-0060): MCP `request_sql_model` and `request_dashboard`; draft checks shared in `drafts.py`. `test_actions.py`
(+3), e2e dashboard request in `test_13_mcp.py`, `AppRequests.test.tsx`.
Step 17 (ADR-0061): the agent proposes edits to SQL models (`propose_model_edit`), shown as a diff; `expected_sql` guards
against overwriting. New eval case `edit_model`. `test_agent_models.py` (+3), `linediff.test.ts`, `Agent.test.tsx`.
Step 18 (ADR-0062): the agent adds and changes dashboard widgets as proposals (`propose_dashboard_widget`), with read tools
`list_dashboards` and `get_dashboard`. New eval case `add_widget`. `test_agent_dashboards.py` (+4), `Agent.test.tsx`,
e2e `test_13_mcp.py`.
Versions set to 1.2.0 (CHANGELOG `[1.2.0]`), released by dispatching release.yml (run 51064567906).
Step 19 (ADR-0063, after 1.2.0): the local model is warmed when the Assistant page opens. `test_agent_warm.py` (5),
`Agent.test.tsx`.
Step 20 (ADR-0064): 20 eval cases with three wordings each; `--all-questions` asks all 60. `test_evals.py`.
Step 21 (ADR-0065): the agent proposes schedules, data tests and table descriptions; three more eval cases (23). Missing tool
arguments no longer fail the turn. `test_agent_changes.py` (11), `Agent.test.tsx`, `test_evals.py`.
Step 22 (ADR-0066): data quality issues across all tables (route, MCP tool `list_quality_issues`, home page card), eval case
`quality` (24). `test_quality_issues.py` (3), `QualityIssues.test.tsx`.
Step 23 (ADR-0067): numbers in answers are checked against what was looked up (`test_grounding.py`), a query is planned before
it is proposed, an empty reply is nudged once, and an answer cut off by a full context says so (`test_agent.py`).
Note: the first runs of the new eval cases on 2026-12-22 used a test server with a 4,096-token context (the bundled one has
16,384), so their scores do not count. They led to the changes of this step.
Valid run 2026-12-22, bonsai-2:9b, 16k context, 4-core CPU: 6 of 8 passed (`follow_up`, `missing_data`, `quality`,
`add_tests`, `describe_column`, `log_injection`), 155 to 730 s per case. `schedule` failed because the model left the name out and
`write_query` because it did not join a second table.
Step 24: a schedule's name defaults to its pipeline's, a repeated failing call is pointed out to the model, the instructions
say to join when a column is missing, and the evaluation report is written after every case.
Both cases passed when run again with these changes (`schedule` 278 s, `write_query` 322 s; one run each).
Step 25 (ADR-0068): what uses a table or column (route, MCP tool `table_usage`, "Used by" card, warning on model edits), eval
case `usage` (25). `test_usage.py` (27), `test_agent_models.py`, `TableUses.test.tsx`.
mimo-v2.6:9b on 2026-12-22, same 8 cases, 16k context and CPU (other tests ran beside it, so times are rough): 6 of 8 passed, 112
to 346 s per case. `quality` failed on two empty replies and `write_query` because it did not join. Bonsai-2 also passed 6 of 8 in its
first run, at half the download, so the small tier stays.
Step 26: after two empty replies the model answers without tools (`test_agent.py`), and a query with a missing column is told which
tables have it (`test_evals.py`). `quality` then passed on mimo (194 s), and so did the new `usage` (189 s); one run each.
Bonsai-2 passed `quality` (422 s), `usage` (504 s) and `join` (235 s) with these changes, one run each.
`write_query` failed on both models, and `join` on mimo: they ran the same successful query again and again instead of looking for
the table that has the country. Step 27: a repeated call that already worked is pointed out, and a repeated proposal is not
proposed twice (`test_agent.py`). Those cases still have to be run with step 27.
Release 1.3.0 published 2026-12-22 (tag `v1.3.0`, release run 51119196335): everything since 1.2.0 (ADR-0063 to 0068).
With step 27, bonsai-2 passed `join` (679 s) and found the second table in `write_query`, but the query it then proposed joined on the
wrong column and found nothing.
Step 28 (ADR-0069, after 1.3.0): questions on a schedule (`agent_tasks`, migration `b9d1f3a5c7e8`, Assistant page). `test_agent_tasks.py`
(14), `ScheduledQuestions.test.tsx` (3), e2e `test_a_question_can_be_scheduled`. A proposed query is run for one row, and goes back
to the model once when it finds nothing (`test_evals.py`). On bonsai-2, `write_query` then got as far as that check and ran out of its
8 steps, so the limit is now 12. Not yet run with 12.
Step 29 (ADR-0070): newest scheduled answers on the home page, `propose_question_schedule`, eval case `ask_daily` (26).
`test_agent_tasks.py` (15), `ScheduledAnswers.test.tsx`, `Agent.test.tsx`. No real-model run of `ask_daily` yet.
Step 30 (ADR-0071): failed runs explained without asking (`failures.py`, `run_explanations`, migration `c1e3f5a7b9d2`, run page).
`test_failures.py` (10), `RunDetail.test.tsx`, e2e `test_04`. Not tried with a real model yet.
Step 31 (ADR-0072): failing pipelines on the home page and in `list_failing_pipelines`, eval case `broken` (27).
`test_failing_pipelines.py` (2), `FailingPipelines.test.tsx`, e2e `test_04`.
Version 1.4.0 is prepared: everything since 1.3.0 (ADR-0069 to 0072) and sqlparse 0.6.1.
Release 1.4.0 published 2026-12-22 (tag `v1.4.0`, release run 51163439244).
Step 32 (ADR-0073, after 1.4.0): fixes for failed SQL models, `_check_plans` in `drafts.py`, eval case `fix_model` (28).
Step 33 (ADR-0074): `request_model_edit` for connected apps, `ModelChange.tsx`. `test_actions.py`, `AppRequests.test.tsx`, e2e `test_13`.
Step 34 (ADR-0075): workflow `model-eval` scores a local model on free runners in parallel parts; case `explain_failure`. `test_model_eval.py`, `test_evals.py`. First full run 2026-12-22 on GitHub's runners
(`bonsai-2:9b`, one wording, run 51188862415, branch of step 35): 27 of 29, 194 to 1,161 s per case. Failed: `propose_refresh`, `write_query`.
Step 35 (ADR-0076): the agent's instructions leave out rules for tools it is not offered; repeated calls end; a failing pipeline is
named before a refresh (case `refresh_failing`). `test_agent_warm.py`, `test_agent.py`, `test_evals.py`.
The same run on main before step 35 (51188262486): 28 of 29. All wordings of three cases after it (run 51198133937): `refresh_failing` 3 of 3,
`propose_refresh` 1 of 3, `write_query` 0 of 3.
Step 36 (ADR-0077): SQL in an answer becomes a query card, a hint for unused aliases, proposals without asking first. `test_agent.py`, `test_evals.py`.
All 30 cases in all three wordings after step 36 (2026-12-23, run 51205965048, `bonsai-2:9b`): 77 of 90. Weakest: `propose_refresh` and
`write_query`, 1 of 3 each.
Step 37 (ADR-0078): offers become proposals, corrected aliases, single rows in words, missing tables named. `test_agent.py`, `test_evals.py`.
The same run after step 37 (run 51221569774): 82 of 90, `write_query` 3 of 3, `propose_refresh` 1 of 3.
Step 38 (ADR-0079): chart fields filled in, no accidental widget replacement, role limits in the instructions. `test_agent_dashboards.py`,
`test_agent_warm.py`. Version 1.5.0.
Step 39 (ADR-0080): the agent knows today's date. `test_agent_warm.py`.
Step 40 (ADR-0081): claims of changes without a proposal go back; a draft that keeps nothing of a widget is added beside it.
`test_agent.py`, `test_agent_dashboards.py`.
The full run on step 40 (51250057747): 85 of 90; `propose_refresh` and `add_widget` 3 of 3.
Step 41 (ADR-0082): notes on usage lookups and on reading a SQL model. `test_evals.py`.
Release 1.5.0 published 2026-12-23 (tag `v1.5.0`, release run 51264561164).
The five weakest cases after step 41 (run 51265205462): 12 of 15; `usage` and `edit_model` 3 of 3.
Step 42 (ADR-0083): `lost_groups` and `draft_table_docs` in `drafts.py`, `_pipeline_note` in `agent.py`. `test_evals.py`.
The full run on step 42 (51797542512): 87 of 90. Its three failures led to `_asked_group` and `_nothing_matched` in `agent.py`.
The nine cases that the last fixes touch (run 51810126106): 27 of 27.
Step 43 (ADR-0084): `versions.py`, table `asset_versions` (migration `d3f5b7c9e1a4`), `History.tsx`, MCP tool `model_history`, eval case
`undo_edit` (31 cases, 93 questions). `test_versions.py`.
The model cases on step 43 (run 51815616726): 13 of 15; `undo_edit` 2 of 3, `edit_model` 2 of 3.
Step 44 (ADR-0083): `_not_the_model` in `agent.py`, and "I can propose" counts as an offer. Version 1.6.0 is prepared.
The full run on step 44 (51820790964, 31 cases): 89 of 93. The four misses ended in an offer that was not followed up.
Release 1.6.0 dispatched 2026-12-25 (run 51831698570).
Step 45 (ADR-0085): `ASKED`, `DO_IT` and `_insist` in `agent.py`.
Cases that propose changes, on step 45 (51832229849): 35 of 36.
Release 1.6.0 published 2026-12-25: tag, GitHub release and five images for amd64 and arm64 verified.
Step 46 (ADR-0086): restricted schemas: `lakehouse/restricted.py`, table `restricted_schemas`, routes
`/catalog/restricted-schemas`, `RestrictedSchemas.tsx`.
Step 47, version 1.7.0: `create_as` in `lakehouse/query.py` runs `CREATE TABLE … AS` in two steps; one more wording of an offer.
Step 48 (ADR-0087): projects as text files: `project_files.py`, `routers/project_files.py`, `python -m openlakehouse_sdk`,
`ProjectFiles.tsx`; `mdl_*` schemas can be restricted.
Merged as PR 70. Real-model check of `undo_edit` and `fix_model` with `bonsai-2:9b`: 6 of 6 (run 51853991105).
Step 49 (ADR-0088): notebook history (`versions.keep_notebook`, routes in `routers/notebooks.py`) and notebooks in the project files.
Step 50: version 1.8.0. Recommended open models checked again on 2026-12-25: nothing newer for the tiers. Behind the latest: DuckDB
(2.0.1 is out), FastAPI, PyArrow, marimo.
Step 51 (ADR-0089): DuckDB 2.0.1 with the SQL meaning of 1.5 (`connect`, `AS_BEFORE` in `lakehouse/query.py`), FastAPI 0.168.3, Dagster
1.13.35, Trino client 0.341.0. PyArrow 27.0.0 is out since 2026-12-21; wait for a patch release or a few weeks.
Step 52 (ADR-0090): connected coding agents read a project as files (`get_project_files`) and request changes to several of them
(`request_project_changes`): `project_changes.py`, `ProjectChange.tsx`, the number of waiting requests in the menu. `Shell.test.tsx`, `test_project_changes.py`, `AppRequests.test.tsx`, e2e `test_13`.
Step 53 (ADR-0091): the assistant drafts notebooks (`notebook_draft.py`, `propose_notebook`, eval case `draft_notebook`). `test_agent_notebooks.py`.
Step 54 (ADR-0092): Build now after a model change (`BuildNow.tsx`), several names in `select`, `next` in `get_request`.
Step 55 (ADR-0093): full acceptance run and report in `release.yml` (`scripts/acceptance_report.py`). First used by release 1.9.0. Step 56: version 1.9.0.
Step 57 (ADR-0094): change columns and go back (`table_columns.py`, `ColumnChanges.tsx`, `request_column_changes`). `test_table_columns.py`, e2e `test_28`.
Step 58 (ADR-0095): column lineage (`column_lineage.py`, `ColumnLineageCard.tsx`, MCP tool `column_lineage`). `test_column_lineage.py`, e2e `test_14`.
Next (ROADMAP M9): see the list there.
Step 59 (ADR-0096): metrics defined once, on dashboards and as requests from connected apps (`metric_defs.py`, `routers/metric_definitions.py`, `Metrics.tsx`, MCP tools `list_metrics` and
`query_metric`, three evaluation cases). `test_metric_defs.py`, e2e `test_29`.
Step 60 (ADR-0097): alerts on metrics (`metric_alerts.py`, `MetricAlerts.tsx`). `test_metric_alerts.py`, e2e `test_29`. `test_migrations.py`
checks that the migrations match the models.
Step 61 (ADR-0096): the assistant suggests metrics for a table (`suggest_metrics.py`) and proposes one in chat
(`propose_metric`, evaluation case `define_metric`). `test_metric_defs.py`, `test_evals.py`, `Agent.test.tsx`, e2e `test_17`.
Step 62 (ADR-0098): AI columns (`ai_columns.py`, pipeline `ai_columns`, `AiColumns.tsx`). `test_ai_columns.py`, e2e `test_30`.
Step 63 (ADR-0099): search rows by meaning (task `embed`, `search_rows`, `RowSearch.tsx`). `test_ai_columns.py`, e2e `test_30`.
Step 64 (ADR-0100): documents as rows (`documents.py`, `read_document.py`). `test_connectors_documents.py`, e2e `test_31`.
Step 65 (ADR-0101): scanned pages read by a local vision model (`llm.read_picture`, `./olh assistant scans on`). Same test files.
Step 66 (ADR-0102): files loaded by asking the assistant (`load_files.py`, tools `list_files` and `propose_load_files`, **Add files** in the chat).
`test_load_files.py`, `test_evals.py` (two new cases), `Agent.test.tsx`, e2e `test_31`.
Step 67 (ADR-0103): metrics split by columns of other tables (`metric_defs.Lookup`, migration `f2a4c6e8b0d3`). `test_metric_defs.py`,
`Metrics.test.tsx`, `test_evals.py` (two new cases), e2e `test_29`.
Step 68 (ADR-0104): why a metric changed (`metric_changes.py`, tool `explain_metric_change`, card **What changed**).
`test_metric_changes.py`, `MetricWhy.test.tsx`, `test_evals.py` (one new case), e2e `test_29`.
Step 69 (ADR-0105): alerts say which groups made the difference (`metric_alerts.explain`, migration `a7c9e1b3d5f8`).
`test_metric_alerts.py`, `MetricAlerts.test.tsx`, e2e `test_29`.
Step 70 (ADR-0106): set an alert by asking (`propose_metric_alert`, `drafts.check_alert`). `test_metric_alerts.py`,
`Agent.test.tsx`, `test_evals.py` (one new case).
Step 71 (ADR-0107): alerts for unusual values (`metric_alerts.against_usual`, migration `b9d2f4a6c8e1`).
`test_metric_alerts.py`, `MetricAlerts.test.tsx`, `test_evals.py` (one new case), e2e `test_29`.
Step 72 (ADR-0108): review of all metrics (`metric_review.py`, tool `review_metrics`). `test_metric_review.py`,
`MetricReview.test.tsx`, `test_evals.py` (one new case), e2e `test_29`.
Step 73 (ADR-0109): forecasts of metrics (`metric_forecast.py`, tool `forecast_metric`). `test_metric_forecast.py`,
`MetricForecast.test.tsx`, `test_evals.py` (one new case), e2e `test_29`.
Step 74 (ADR-0110): share a restricted schema with people (`schema_shares`, `restricted._sync_shares`).
`test_schema_shares.py`, `RestrictedSchemas.test.tsx`, e2e `test_26`.
Step 75 (ADR-0111): goals on metrics (`metric_goals.py`, `Goal` in `metric_defs.py`). `test_metric_goals.py`,
`MetricGoal.test.tsx`, `test_evals.py` (one new case), e2e `test_29`.
Step 76 (ADR-0112): ask the assistant and see goals on the Home page (`HomeAsk.tsx`). `HomeAsk.test.tsx`,
`Agent.test.tsx`, browser `test_assistant.py`.
Step 77 (ADR-0113): checked answers (`checked.py`, `CheckedAnswer.tsx`, tool `find_checked_queries`). `test_checked_queries.py`,
`CheckedAnswer.test.tsx`, e2e `test_17`.
Step 78 (ADR-0114): share a restricted schema with a provisioned group (`schema_group_shares`). `test_schema_group_shares.py`,
`RestrictedSchemas.test.tsx`, e2e `test_25`.
Step 79 (ADR-0115): real daily weather from NOAA (`domains/weather`, `weather_medallion`, `gld_weather.dim_location`), dashboard
`weather-overview`. `domains/weather/tests`, e2e `test_32`, weekly `live-data.yml`.
Step 80 (ADR-0116): `markets_medallion` loads the real exchange rates of the European Central Bank; the generator is gone. `domains/markets/tests`,
e2e `test_01`, weekly `live-data.yml`.
Step 81 (ADR-0117): `filings_medallion` loads yearly figures of US listed companies from the SEC (12,849 company years in 30 seconds on 2026-12-26).
`domains/filings/tests` (15), e2e `test_33`, weekly `live-data.yml` where `SEC_CONTACT` is set.
Step 82 (ADR-0118): `crypto_medallion` loads daily prices and hourly funding of futures on Hyperliquid (4 coins, 90 days, 8,640 hours on 2026-12-26).
`domains/crypto/tests` (13), e2e `test_34`, weekly `live-data.yml`.
Step 83 (ADR-0119): `numerai_medallion` downloads Numerai's real data in the installation; the generator is gone. `domains/numerai/tests` (52) and e2e
`test_11` on 16 rows written by hand. Not run against Numerai itself: its terms and ADR-0023 keep the data out of this environment.
Step 84 (ADR-0120): `positions_medallion` loads the CFTC's Commitments of Traders (53,029 rows, 157 reports, 509 markets in 6 seconds on 2026-12-26).
`domains/positions/tests` (13), e2e `test_35`, weekly `live-data.yml`.
Step 85 (ADR-0121): `commodities_medallion` loads the World Bank's monthly prices (50,583 prices of 71 commodities since 1960 on 2026-12-26).
`domains/commodities/tests` (9), e2e `test_36` with a join to the futures positions, weekly `live-data.yml`. Bar charts name every bar (`charts.test.ts`).
Step 86 (ADR-0122): `agriculture_medallion` loads the USDA's balances of farm goods (67,958 balances of 61 goods in 213 countries since 2000 on 2026-12-26).
`domains/agriculture/tests` (16), e2e `test_37`, weekly `live-data.yml`.
Step 87 (ADR-0123): `yields_medallion` loads the US Treasury's daily rates (128,301 rates of 19 maturities on 9,251 days on 2026-12-26).
`domains/yields/tests` (12), e2e `test_38`, weekly `live-data.yml`.
Step 88 (ADR-0124): the assistant offers to load data that is missing. `test_loadable.py` (23), `test_evals.py`, evaluation cases `load_missing` and
`missing_for_analyst`.
Step 89 (ADR-0125): `countries_medallion` loads 27 yearly figures of every country (289,763 values of 217 countries and 79 groups on 2026-12-26).
`domains/countries/tests` (15), e2e `test_39`, weekly `live-data.yml`. Scatter plots name their points (`charts.test.ts`).
Step 90 (ADR-0126): `yields_medallion` also loads the euro area since 2004 from the ECB (125,455 rates on 2026-12-26). `domains/yields/tests` (17), e2e `test_38`.
Step 91 (ADR-0127): `debt_medallion` loads the US national debt (8,461 days since 1993, 17 kinds of securities on 2026-12-26). `domains/debt/tests` (15), e2e
`test_40`, weekly `live-data.yml`.
Step 92 (ADR-0128): the card **Real data** lists the eleven sources with their state and loads them. `test_loadable.py`, `RealData.test.tsx`, e2e `test_40`,
browser `test_real_data.py`.
Step 93 (ADR-0129): each source names the schedule that keeps it up to date; one click, or the assistant, makes it. `test_loadable.py`,
`RealData.test.tsx`, e2e `test_40`.
Step 94 (ADR-0130): `filings_medallion` also loads quarters (107,967 figures of 2024 and 2025 on 2026-12-26). `domains/filings/tests` (19), e2e `test_33`.
Step 95 (ADR-0131): `debt_medallion` also loads the interest of each month (199 months on 2026-12-26). `domains/debt/tests` (19), e2e `test_40`, weekly `live-data.yml`.
Step 96 (ADR-0132): `europe_medallion` loads eleven monthly figures of 38 European countries (136,955 values on 2026-12-26). `domains/europe/tests` (14), e2e `test_41`,
weekly `live-data.yml`.
Step 97 (ADR-0133): the chart type `map` colours countries. `worldMap.test.ts` (6), `Dashboards.test.tsx`, browser `test_real_data.py`.
Step 98 (ADR-0134): pipelines and metrics name their joins. `test_joins.py`, `TableJoins.test.tsx` (2), e2e `test_42_joins.py` (4), evaluation cases
`two_sources` and `rank_two_sources`.
Step 102 (ADR-0138): a table search of the assistant brings columns and joins. `test_evals.py`.
Step 103 (ADR-0139): a query that mixes the rows of every year is noticed. `test_joins.py`, `test_evals.py`.
Step 104 (ADR-0140): `us_banks_medallion` loads 27,845 banks, 241,765 bank quarters and 4,120 failures from the FDIC (2026-12-26). `domains/banks/tests` (14), e2e `test_45`, weekly `live-data.yml`.
Step 143 (ADR-0181): `roads_medallion`, 1,872,464 deadly crashes with 2,080,576 deaths (1975 to 2024) and 30,592 recalls on 2026-12-27. `domains/roads/tests`, e2e `test_66`, weekly `live-data.yml`.
Step 144 (ADR-0182): `openlakehouse-api rebuild-catalog` registers the tables of the storage that the catalog lost. 285 real tables came back in 16 seconds, rows compared. `test_rebuild_catalog.py`, last step of `scripts/acceptance.sh`.
Step 152 (ADR-0190): the assistant is told when the rows of its result do not say what they are about. Found with `bonsai-2:9b` on the full college tables. `test_asked.py`, evaluation case `best_degrees`.
Step 153 (ADR-0191): the assistant gets the names of the codes in a result, looked up in the declared dimension with the rights of the user. `test_asked.py`, `test_evals.py`.
Step 154 (ADR-0192): maps of all 3,144 counties, seen with the real figures of health and county profiles. `worldMap.test.ts`, `test_agent_dashboards.py`, e2e `test_71`.
Step 155 (ADR-0193): `regulations_medallion`, 38,271 rules, 24,278 proposed rules (2015 to 2026) and 8,633 presidential documents (1994 to 2026) with 1,555 executive orders on 2026-12-27, asked for in a minute. `domains/regulations/tests`, e2e `test_73`, weekly `live-data.yml`.
Step 156 (ADR-0194): `ai_models_medallion`, 3,920 AI models, 292 with a capability index, 1,905 scores in 14 tests, 183 chips, 101 data centers with 21 GW and 482 supercomputers on 2026-12-27. `domains/aimodels/tests`, e2e `test_74`, weekly `live-data.yml`.
Step 157 (ADR-0154, ADR-0155): `holders_medallion` and `trading_medallion`, both run on the SEC's own files on 2026-12-27: one quarter of trading has 586,406 rows of 9,497 stocks and funds. All trades, visible and hidden, lie within 0.2% of both totals of the SEC, and volumes agree. `domains/filings/tests`, e2e `test_50`.
Step 158 (ADR-0195): `insiders_medallion`, what directors, officers and large owners buy and sell of their own company. `domains/filings/tests/test_insiders.py`, e2e `test_50`.
Step 159 (ADR-0196): `offerings_medallion`, who raises private money in the USA, by industry, state and month: 171,866 notices of 111,533 companies and funds in the three years to September 2026. `domains/filings/tests/test_offerings.py`, e2e `test_50`.
Step 160 (ADR-0197): pull requests ask only the public sources whose own code changed. `apps/api/tests/test_live_domains.py`.
Step 161 (ADR-0198): `company_profiles`, 13 figures of about 6,100 US listed companies (2026-12-27) in one row each, its ranks and similar companies. `domains/filings/tests/test_company_profiles.py`, e2e `test_75`, `test_42`.
Step 162 (ADR-0199): the assistant is told when its query mixes kinds of rows that must stay apart, or ranks only names that it chose itself. `test_asked.py`; 2 of 427 queries of the dashboards get the note.
Step 163 (ADR-0200): `ingest_changes` follows a PostgreSQL table through its log. `test_connectors_changes.py` (needs `OLH_CONNECTORS_TEST_PG`), e2e `test_76` with its own database.
Step 164 (ADR-0201): the assistant gets the whole corrected query when its own misses the period, the kind of rows or ranks a list it chose. `test_asked.py`, evaluation case `private_money` with real figures.
Step 165 (ADR-0202): failed runs and alerts are told outside the platform (Slack, Mattermost, ntfy, e-mail, webhooks). `apps/api/tests/test_notify.py`, `NotifyTargets.test.tsx`, e2e `test_77`.
Step 166 (ADR-0203): country profiles, 217 countries with 27 figures from seven pipelines. `domains/places/tests/test_country_profiles.py` on the real tables, dashboard template, e2e `test_78`.
Step 167 (ADR-0204): security flaws, 434,773 with maker, severity and kind of mistake, 1,867 used in attacks. `domains/vulnerabilities/tests/test_vulnerabilities.py` on 1,269 real records, dashboard template, e2e `test_79`.
Step 168 (ADR-0205): the assistant notices that the data ends before the period that was asked for. `test_asked.py`, `test_evals.py` with the real figures of private money.
Step 169 (ADR-0206): start page, search and table list read only tables that changed; 430 tables in 0.8 seconds. `apps/api/tests/test_outline.py`, e2e `test_26`.
Step 170 (ADR-0207): `climate_medallion`, temperature, rain and drought of 3,142 counties by month since 1895 (4,957,226 rows). `domains/climate/tests/test_climate.py` on real lines, dashboard template, e2e `test_80`, weekly `live-data.yml`.
Step 171 (ADR-0208): the assistant notices `COUNT(deaths)` where `SUM(deaths)` is meant. `test_asked.py`, `test_evals.py` (`attacked_makers`).
Step 172 (ADR-0209): climate in the county profiles. `test_places_profiles.py`, e2e `test_71_county_profiles.py`.
Step 173 (ADR-0210): businesses, jobs and wages by county and industry. `domains/businesses/tests`, e2e `test_81_businesses.py`, `test_42_joins.py`.
Step 174 (ADR-0211): new homes by county and state, and `conform()` stops on a column under another name. `domains/homes/tests`, `test_conform.py`, e2e `test_82_new_homes.py`, `test_42_joins.py`, `test_71_county_profiles.py`.
Step 175 (ADR-0212): US nonprofits. `domains/nonprofits/tests`, e2e `test_83_nonprofits.py`, `test_42_joins.py`.
Step 176 (ADR-0213, ADR-0214): international football, and descriptions that follow the version. `domains/football/tests`, `test_table_descriptions.py`, e2e `test_84_football.py`, `test_42_joins.py`.
Step 177 (ADR-0215): war and organized violence. `domains/conflicts/tests`, e2e `test_85_conflicts.py`, `test_42_joins.py`.
Step 178 (ADR-0216): the assistant is told when it ranks by a change in percent although the question asks for the most. `test_asked.py`; none of the 505 queries of the dashboards gets the note.
Step 179 (ADR-0217): refugees and asylum. `domains/refugees/tests`, e2e `test_86_refugees.py`, `test_42_joins.py`, `test_asked.py` (people counted each year are not added up over years).
Step 180 (ADR-0218): the search by meaning keeps its vectors after a restart, and learns new tables in the background. `test_semantic.py`.
Step 181 (ADR-0219): the tools for drafts are offered when needed, so the prompt of a question is 42% shorter. `test_agent_warm.py`.
Step 182 (ADR-0220): the assistant is told between which years a change lies when it reads one of an older year. `test_asked.py`; found by asking bonsai-2:9b on the real tables.
Step 183 (ADR-0221): a corrected query runs when the model repeats a wrong one, and an answer from a rejected result is questioned once and then marked. The refugee tables say `host`. `test_agent_doubt.py`, `test_asked.py`.
Step 184 (ADR-0222): the assistant searches the tables before it says that there is no data. `test_agent_looks.py`.
Step 185 (ADR-0223): a filter that finds nothing is sent to the column that has the whole value. `test_evals.py`.
Step 186 (ADR-0224): promised proposals are made, `distance_km` as a column gets the right call, and a period that begins too early is corrected. Found by the evaluation of 1.67.0. `test_agent_promises.py`, `test_asked.py`.
Step 187 (ADR-0225): a count compared with 1 as if it were a yes or no is explained. `test_agent_promises.py`.
Step 188 (ADR-0226): a metric in money or percent does not answer how many. `test_agent_promises.py`.
Step 189 (ADR-0227): the last step keeps the tools, so a local model reads only what is new. `test_agent.py`; found by asking bonsai-2:9b about football teams.
Step 190 (ADR-0228): what medicines cost US pharmacies. 17.8 million prices in 14 files, 4.1 million kept, 10,685 medicines, in 55 seconds on 2026-12-27. `domains/medicines/tests`, e2e `test_87_medicines.py`, `test_42_joins.py`, weekly `live-data.yml`.
Step 191 (ADR-0229): the search for tables counts shared words as well as meaning. On 496 real tables and 48 questions the right one comes first 39 times instead of 36, and for 37 questions in everyday words 25 times instead of 20. Without an embedding model words do it alone. `test_semantic.py`.
Step 192 (ADR-0230): a local model whose process ended in the middle of an answer is asked once more, and the second time the message says what to do. `test_llm.py`.
Step 193 (ADR-0231): a sum over rows that a join repeats is found by asking the joined table, for the assistant and all connected apps. No false alarm in the 528 queries of the dashboard templates on real tables. Road deaths by state and by year have deaths for each 100,000 people (2024: 11.55; Mississippi 25.52, Rhode Island 4.68). `test_repeats.py`, `domains/roads/tests`.
Step 194 (ADR-0232): `households_medallion`, nine editions of the American Community Survey, 2021 to 2025, 1.3 million cells, 3,228 rows of cities and 12,575 of counties, in 90 seconds on 2026-12-28; states and counties add up exactly to the country. `domains/households/tests`, e2e `test_88`, `test_42`, weekly `live-data.yml`.
Step 195 (ADR-0233): an answer that puts off a part of the question goes back to the model once. None of 67 recorded answers was sent back without need. `test_agent.py`.
Step 196 (ADR-0234): the two wrong answers in the evaluation of 1.71.0: a count that kept the filter of a metric, and keys in place of names. `test_agent_promises.py`.
Step 197 (ADR-0235): state profiles, 50 states and the District of Columbia with 34 figures from ten pipelines. `domains/places/tests/test_state_profiles.py` on the real tables, dashboard template, e2e `test_89`, `test_42`.
Step 198 (ADR-0236): the newest whole year when a question names none, and a second query when a question asks for two rankings, both from one wrong answer on the real tables. `test_asked.py`, `test_agent.py`.
Step 199 (ADR-0237): the third wrong answer in the evaluation of 1.71.0, a query grouped by the column that the question names one value of. `test_asked.py`.
Step 200 (ADR-0238): `planet_medallion`, 28,262 readings of 20 series since 1850 in 7 seconds on 2026-12-28. 2024 was the warmest year, 1.43 °C above 1850 to 1900. `domains/planet/tests`, e2e `test_90`, `test_42`, weekly `live-data.yml`.
Step 201 (ADR-0239): before the assistant says that there is no data, it reads the tables that fit best. The question about Texas on the real tables: right rows after that and after ADR-0235's ranks. `apps/api/tests/test_agent_looks.py`.
Step 202 (ADR-0240): `population_medallion`, 1,085,425 rows of the UN's edition of 2024 in 16 seconds on 2026-12-28. 9.66 billion people in 2050, the most in 2084. `domains/population/tests`, e2e `test_91`, `test_42`, weekly `live-data.yml`.
Step 203 (ADR-0241): `space_medallion`, 7,472 launches from 44 sites and 84,253 objects of the catalogue GCAT, loaded on 2026-12-28. 310 launches in 2026 so far, 17,359 satellites that work. `domains/space/tests`, e2e `test_92`, `test_42`, weekly `live-data.yml`.
Step 204 (ADR-0242): `search_catalog` without a hit names the tables that are about the text. The small model had asked it four times about a forecast of the population, heard nothing, and said that there is none. `apps/api/tests/test_loadable.py`.
Step 205 (ADR-0243): country profiles with 37 figures: ages, migration, people in 2050, satellites and rocket launches. Built on real tables on 2026-12-28. Ties are told in `standing`. `domains/places/tests/test_country_profiles.py`.
Step 206 (ADR-0244): `wealth_medallion`, 119,200 figures of the Federal Reserve for 149 quarters, loaded on 2026-12-28 in 2 seconds. The top 1% own 29.0% of the wealth, the bottom half 2.5%. `domains/wealth/tests`, e2e `test_93`, `test_42`, weekly `live-data.yml`.
Step 207 (ADR-0245): the small model asked five times for the year 2024 in a table that has 2026, and gave up. `asked.beyond` and `asked.wrong_end` give it the corrected query. Both checked with its own queries on the real tables. `test_asked.py`, `test_evals.py`.
Step 208 (ADR-0246): MiniCPM5-15B-A2.5B on our questions: 52 of 58 right, median 185 s a question (bonsai-2:9b: 63 of 67, 575 s). Nine questions of one part were not asked, because the server stopped answering. Three of its misses were ours and are repaired. `test_agent_dashboards.py`, `test_metric_defs.py`.
Step 209 (ADR-0247): `borders_medallion`, 277,772 counts of 118 border crossings from January 1996 to October 2026, loaded on 2026-12-28 in seconds. In 2025, 182.8 million entries from Mexico and 36.6 million from Canada, 21% fewer than in 2024. `domains/borders/tests`, e2e `test_94`, `test_42`, weekly `live-data.yml`.
Step 210 (ADR-0248): `hurricanes_medallion`, 88,868 places on the tracks of the storms since 1851, loaded on 2026-12-28 in 14 seconds with the season of 2026. Landfalls that the Center does not mark are worked out from the track: tried on 1991 to 2025, 59 of 62 hurricanes that hit the USA were found. `domains/hurricanes/tests`, e2e `test_95`, `test_42`, weekly `live-data.yml`.
Step 211 (ADR-0249): the small model said that it "would need to query the fact tables" and stopped. It is sent back to do it. `test_agent_looks.py`.
Step 212 (ADR-0250): `foods_medallion`, 13,648 foods and dishes with 502,590 amounts of 43 nutrients, loaded on 2026-12-28 in 8 seconds. The source has two servers, and one of them has an archive without half of its files: it is asked for again. Nine amounts with a wrong unit are left out after Bronze. `domains/foods/tests`, e2e `test_96`, `test_42`, weekly `live-data.yml`.
Step 213 (ADR-0251): `government_cash_medallion`, 495,069 lines of the Daily Treasury Statement from 2005-10-03 to 2026-12-23. The lines add up to the Treasury's totals on all 1,174 days that have them. 20 themes stay the same when the Treasury renames its lines. The customs agency paid out 143 billion dollars from May to September 2026, against 1 to 3 a month before: tariffs paid back. `domains/debt/tests/test_government_cash.py`, e2e `test_97`, `test_42`, weekly `live-data.yml`.
Step 214 (ADR-0252): the assistant answered with 2023 as the newest year, and its result had 2024 to 2026 in the first rows. It is now told which newest row it left out, once. `test_asked.py`, `test_agent_looks.py`.
Step 215 (ADR-0253): `occupations_medallion`, 1,016 occupations with 18,838 tasks and 146,551 ratings of skills of O*NET 31.1, loaded on 2026-12-28 in 17 seconds. The index of AI use names tasks by their words, and 18,678 fit. O*NET asks about education with a new scale since 2026, and both are read. `domains/occupations/tests`, e2e `test_98`, `test_42`, weekly `live-data.yml`.
Step 216 (ADR-0254): the README said "pre-1.0", named four planned things that are done, and one dataset of 66. It is written anew, with pictures of real dashboards, and `docs/data.md` comes from the pipelines (`scripts/data_catalog.py`). Tests: `apps/api/tests/test_data_catalog.py`.

Step 217 (ADR-0255): the Assistant page said "never table rows", which was only true for the two helpers in the SQL editor. It now names what is sent and to which server. An answer that rests on rows went to a cloud fallback with the next question of the same conversation, and no longer does. `release_check.py` refuses two sections for one version in the changelog, which 1.84.0 and 1.85.0 had. Tests: `test_earlier_answers_that_rest_on_rows_stay_local`, `test_the_status_says_what_goes_to_cloud_fallbacks`, `test_release.py`.Step 151 (ADR-0189): `health_medallion`, 114,609 health measures of 3,144 counties, 59,000 rows of overdoses by state and 235,650 by county (to July and March 2026), 21 causes of death, in a minute on 2026-12-27. `domains/health/tests`, e2e `test_72`, weekly `live-data.yml`.
Step 218 (ADR-0256): asked on the real border figures, `bonsai-2:9b` wrote "2019: +1.7%" for -1.7556. Such a sign is now checked, and rows for the model have 4 decimals at most. Tests: `apps/api/tests/test_grounding.py`.Step 150 (ADR-0188): `county_profiles`, 3,115 counties with 13 figures of eight pipelines, their ranks and similar counties, in 3 seconds on 2026-12-27. `domains/places/tests`, e2e `test_71`.

Step 219 (ADR-0257): `mortgages_medallion`, 160,512 numbers about 122 million applications of 2018 to 2025, loaded on 2026-12-28 in 250 seconds. 3.59 million mortgages to buy a home in 2025, 1.6% more than in 2024, and 22.6% of the decided applications were refused. The search of the assistant now puts the Gold table of a source before its Silver and Bronze ones. It also refuses to add up twelve-month totals (`test_a_total_of_twelve_months_beside_the_payments_of_each_day_is_left_out`). Tests: `domains/mortgages/tests`, `test_the_finished_table_of_a_source_stands_before_its_raw_rows`, e2e `test_99` and `test_42`.

Step 220 (ADR-0258): the online feature store. `publish_features` writes the newest available values of each entity into PostgreSQL, `POST /api/features/online` reads them, and a model that learned from feature views answers from them with `lookup.online`. One entity takes 0.6 ms and 500 take 13 ms, out of 200,000 with ten features (without the check of access and HTTP). An answer of the assistant that stays with an old year after it was sent back now gets a note with the newest rows (ADR-0252). Tests: `test_online.py`, `test_online_values_need_the_right_to_read_the_table`, e2e `test_a_model_answers_from_the_online_store`.

Step 221 (ADR-0259): stress in financial markets. `market_stress_medallion` loads the Financial Stress Index of the US Office of Financial Research, 6,786 trading days from 3 January 2000 to 23 December 2026, into `gld_funding.fct_market_stress_day` (with rank, share of calmer days, change in a month and a year, main cause, five causes, three regions) and `fct_market_stress_year`. Real load on 2026-12-28: worst day 10 October 2008 with 29.32; 23 December 2026 with -2.255, calmer than 67.5% of all days. The causes add up to the index on every day; the regions do not on one day of the source (1 November 2018, 0.108 short), so up to five such days pass. Tests: `test_market_stress.py`, `live.py::test_the_stress_index`, `test_52_funding.py::test_stress_in_the_markets`, `test_loadable.py`, `test_dashboards.py`.

Step 222 (ADR-0260): the full acceptance failed on 1 January 2027, in three places that follow the calendar and not in new work. `moves_medallion` wanted the files of 2024 from a recording that ends in 2023, `vulnerabilities_medallion` wanted the file of 2027 from a recording that ends in 2026, and a test of a yearly goal expected it to be reached on a day when the year has no day yet. A year that is late is now a failed warning check, a hole between two years and a source without any year stop the run. Tests: `test_moves.py::test_a_year_is_loaded_when_all_its_files_are_there`, `test_vulnerabilities.py::test_a_year_that_is_late_warns_and_a_hole_stops_the_run`, e2e 29, 42, 69, 71 and 79 on 1 January.

Step 223 (ADR-0261): the first try of release 1.89.0 failed in one browser test, which waited more than 5 seconds for the first SQL suggestion after 73 minutes of other tests; the second try passed. With every pipeline loaded and the columns known, the suggestion takes 0.4 seconds. In a model of a catalog that serves two requests at once in 0.3 seconds each, a question whose knowledge of 500 tables is older than ten minutes took 2.4 seconds to read its eight tables, one after the other behind the tables that are read ahead. They are now read at once, and the reading ahead waits: 1.2 seconds in the same model, 0.2 instead of 0.8 with eight requests at once. This is the cause that could be shown here, not a proof of what happened in the release. Test: `test_assistant.py::test_the_tables_of_an_answer_are_read_at_once_and_before_those_read_ahead`.

Step 224 (ADR-0262): planets around other stars, and the time of each step of finding the tables for a question. `exoplanets_medallion` loads every confirmed planet from the NASA Exoplanet Archive with one question into `gld_space.fct_exoplanet`, `fct_exoplanets_year` and `fct_exoplanet_finder`, with a dashboard. Real load on 2027-01-02: 6,488 planets of 4,877 stars; Kepler found 2,786 (42.9%), TESS 1,031; 399 were found in 2026; 587 are Earth-size or smaller; the nearest small planet that gets about as much light as Earth is Proxima Cen b at 4.24 light years. Almost half of the masses (47%) are estimates from the radius, so `mass_is` stands beside the mass. Tests: `test_exoplanets.py`, `live.py::test_all_planets_of_other_stars`, e2e `test_92_space.py::test_planets_around_other_stars`. Release 1.90.0 passed the browser test that 1.89.0 failed, on the first try; one run proves no cause, so `assistant.gather_context` now writes a warning with the time of each step when it takes two seconds or more.
Step 149 (ADR-0187): `colleges_medallion`, 12,533 colleges, 209,000 college years (1996 to 2025) and 205,000 programs of colleges in a minute on 2026-12-27. `domains/colleges/tests`, e2e `test_70`, weekly `live-data.yml`.
Step 148 (ADR-0186): `moves_medallion`, 731,950 moves from county to county (2012 to 2024) and 299,109 income groups of counties (2012 to 2023) in 73 seconds on 2026-12-27. `domains/moves/tests`, e2e `test_69`, weekly `live-data.yml`.
Step 147 (ADR-0185): `distance_km` in every query on both engines, and the assistant knows which tables have places. On the real tables 36,127 deadly crashes of 2024 found their closest open station in 1.8 seconds, half of them within 9.9 km. `test_places`, evaluation case `nearest_place`, e2e `test_68`.
Step 146 (ADR-0184): `air_medallion`, 12,010,011 county days (1980 to June 2026), 227,880 monitor years and 20,948 stations in 2.5 minutes on 2026-12-27; the trends agree with those of the EPA. `domains/air/tests`, e2e `test_68`, weekly `live-data.yml`.
Step 145 (ADR-0183): models that choose one of several labels, in training, scoring, serving, checks, questions and proposals. Tried on 31,000 real recalls (component, 23% right against 16%). `test_categories.py`, e2e `test_67`.
Step 142 (ADR-0180): ask a trained model about one case, by the assistant (`list_trained_models`, `ask_model`), the API and a form on the Models page. `test_ask_model.py` (15), `AskModel.test.tsx`, e2e `test_63`.
Step 141 (ADR-0179): `check_model`, models are checked on new rows. A model of loans until 2005 is found out on those of 2006 and 2007: it expected 18% to fail, 35% did. `test_monitoring.py` (10), e2e `test_63`.
Step 140 (ADR-0178): `model_family=best` tries every family on the training rows and keeps the best. A run that cannot start is recorded as failed. `test_choose.py` (5), `test_execution.py` (13).
Step 139 (ADR-0177): `tabicl`, an open foundation model for tables, as a seventh model family. With 500 or 2,000 real rows its probabilities were the best in seven of eight cases. `test_foundation.py` (9), weekly `live-data.yml` with the published weights.
Step 138 (ADR-0176): `elections_medallion`, money in US election campaigns (33,530 candidates, 61,343 committees, 4.8 million payments on 2026-12-27). `domains/elections/tests`, e2e `test_65`, weekly `live-data.yml`.
Step 137 (ADR-0175): `medicare_medallion`, spending of Medicare and Medicaid (5,745 drugs, 3,156 counties; 627 rows without a place set aside, on 2026-12-27). `domains/medicare/tests`, e2e `test_64`, weekly `live-data.yml`.
Step 136 (ADR-0174): ask the assistant for a model. On 2.2 million real loans it leaves out `outcome`, `charged_off_usd` and `term_months` by itself, in 3 seconds. `test_train_plan.py` (18), case `train_model`. `bonsai-2:9b` passed the case with its first wording.
Step 135 (ADR-0173): models that answer yes or no, from text and numbers. On 810,000 real loans AUC 0.66, and 0.96 with a column that leaks, which the run names. `test_tabular.py` (14), e2e `test_63`.
Step 134 (ADR-0172): `loans_medallion`, the loans of the US Small Business Administration (2,207,423 loans of 6,951 lenders, 3 rows set aside, on 2026-12-27). `domains/loans/tests`, e2e `test_62`, weekly `live-data.yml`.
Step 133 (ADR-0171): `flights_medallion`, every flight of the large US airlines (7,680,733 flights of 13 months between 363 airports, loaded in four minutes, on 2026-12-27). `domains/flights/tests`, e2e `test_61`, weekly `live-data.yml`.
Step 132 (ADR-0170): an alert for the wrong direction is sent back to the model. `apps/api/tests/test_metric_alerts.py`.
Step 131 (ADR-0169): sums in an answer of the assistant are worked out again, and corrected. `apps/api/tests/test_grounding.py`.
Step 130 (ADR-0168): `credit_medallion`, debt of households, companies and governments of 43 countries (134,020 values, 10,319 quarters on 2026-12-27). `domains/centralbanks/tests/test_credit.py`, e2e `test_60`, weekly `live-data.yml`.
Step 129 (ADR-0167): the assistant notices figures of a period that is not published in whole. `test_asked.py`, `test_evals.py` (`open_year`).
Step 128 (ADR-0166): `grants_medallion`, grants of the US government with and without Medicaid (8,944 sums of 9 fiscal years, 960 programmes, 268 places on 2026-12-27). It shares its steps with the contracts in `spending.py`. `domains/contracts/tests/test_grants.py`, e2e `test_59`, weekly `live-data.yml`.
Step 127 (ADR-0165): what comes next in the rows of a query, in the SQL editor, as the tool `forecast_series` and in the API. `test_series_forecast.py`, `test_evals.py`, `SeriesForecast.test.tsx`, e2e `test_58`.
Step 126 (ADR-0164): `currencies_medallion`, 147 currencies of 192 countries (114,804 months of a currency, some since 1791, on 2026-12-26) and effective exchange rates of 63 countries. `domains/centralbanks/tests/test_currencies.py`, e2e `test_57`, weekly `live-data.yml`.
Step 125 (ADR-0163): `emissions_medallion`, 221 countries, the EU, the world, ships and planes since 1750 (38,145 years of an area from one file on 2026-12-26). `domains/emissions/tests`, e2e `test_56`, weekly `live-data.yml`.
Step 124 (ADR-0162): `us_counties_medallion`, 3,115 counties and 51 states since 1969 (177,739 years of a county, 899,960 figures from four files on 2026-12-26). `domains/counties/tests`, e2e `test_55`, weekly `live-data.yml`.
Step 123 (ADR-0161): `hazards_medallion`, 1,845,048 storms in the USA from 1996 to August 2026 and 206,482 earthquakes worldwide (31 files, loaded in about two minutes on 2026-12-26). `domains/hazards/tests` (23), e2e `test_54`, weekly `live-data.yml`.
Step 122 (ADR-0160): what is new in the data, on the home page and for the assistant: 33 numbers of 13 pipelines, read in about a second after a run and then remembered. `apps/api/tests/test_news.py` (25), `News.test.tsx`, e2e `test_42`.
Step 121 (ADR-0159): `economies_medallion`, 51 large economies by month and quarter, and the forecasts of the OECD up to 2028 (336,161 numbers since 2000, loaded in 15 seconds on 2026-12-26). `domains/economies/tests` (9), e2e `test_53`, weekly `live-data.yml`.
Step 120 (ADR-0158): `funding_medallion`, US hedge funds, the repo market and money market funds from the Office of Financial Research (535 series with 175,691 numbers, loaded in 12 seconds on 2026-12-26). `domains/funding/tests` (8), e2e `test_52`, weekly `live-data.yml`.
Step 119 (ADR-0157): the assistant notices figures of a whole year that are added up over months. `apps/api/tests/test_asked.py` (24).
Step 118 (ADR-0156): `complaints_medallion`, complaints about banks, credit bureaus and lenders from the CFPB (15,872,801 complaints about 6,234 companies in five years, loaded in 3.5 minutes on 2026-12-26). `domains/complaints/tests` (8), e2e `test_51`, weekly `live-data.yml`.
Step 117 (ADR-0153): `contracts_medallion`, what the US government buys, from whom and where, from USAspending.gov (2,517 sums of three fiscal years on 2026-12-26). `domains/contracts/tests`, e2e `test_49`, weekly `live-data.yml`.
Step 116 (ADR-0152): open interest of every coin and funding at three exchanges by day. `domains/crypto/tests/test_crypto.py` (+6), `live.py` against the exchange.
Step 115 (ADR-0151): checks whether a query answers the question. `apps/api/tests/test_asked.py` (13).
Step 114 (ADR-0150): `budget_medallion`, taxes, spending, deficit and cash of the US government. `domains/debt/tests/test_budget.py` (11), e2e `test_48`.
Step 113 (ADR-0149): `fct_company_year` has investments, dividends, buybacks, cash and debt. `domains/filings/tests` (29), e2e `test_33`.
Step 112 (ADR-0148): `filings_medallion` also loads filings and events of companies. `domains/filings/tests` (27), e2e `test_33`.
Step 111 (ADR-0147): `debt_medallion` also loads the auctions of US debt (9,106 on 2026-12-26). `domains/debt/tests` (31), e2e `test_40`, weekly `live-data.yml`.
Step 110 (ADR-0146): `foreign_holdings_medallion` loads who abroad holds American securities (285,934 values on 2026-12-26). `domains/holdings/tests` (14), e2e `test_47`, weekly `live-data.yml`.
Step 109 (ADR-0145): maps of points. `worldMap.test.ts` (11), `Dashboards.test.tsx`, `test_agent_dashboards.py`.
Step 108 (ADR-0144): `central_banks_medallion` also loads house prices of 57 countries (36,012 rows on 2026-12-26). `domains/centralbanks/tests` (16), e2e `test_44`.
Step 107 (ADR-0143): `house_prices_medallion` loads US house prices of the FHFA (187,213 rows on 2026-12-26). `domains/housing/tests` (15), e2e `test_46`, weekly `live-data.yml`.
Step 106 (ADR-0142): maps of the states of the USA. `worldMap.test.ts` (8), `Dashboards.test.tsx`, `test_agent_dashboards.py`.
Step 105 (ADR-0141): corrected queries and explained codes for the assistant. `test_evals.py`.
Step 101 (ADR-0137): `central_banks_medallion` loads policy rates and inflation of the BIS (842,763 rows on 2026-12-26). `domains/centralbanks/tests` (14), e2e `test_44`, weekly `live-data.yml`.
Step 100 (ADR-0136): the assistant is told how a table writes a value that a query did not find. `test_evals.py`.
Step 99 (ADR-0135): `electricity_medallion` loads what 210 countries make their electricity from (292,986 rows on 2026-12-26). `domains/electricity/tests`, e2e `test_43`, weekly `live-data.yml`.

Release 1.8.0 published 2026-12-26 (tag `v1.8.0`, release run 51869150403).
Release 1.7.0 published 2026-12-25 (tag `v1.7.0`, release run 51852646896).
Release 1.2.0 published 2026-12-22 (tag `v1.2.0`, release run 51064567906).
Release 1.1.0 published 2026-12-18 (tag `v1.1.0`, release run 50332761489). 1.0.0 and 1.0.1 were never published; 1.0.1's arm64 web image failed the scan on Alpine
busybox CVEs whose arm64 fix lagged): web image moved to Debian trixie (ADR-0050; local amd64 build, smoke test and
Grype gate pass), versions 1.1.0, CHANGELOG `[1.1.0]`, published by dispatching release.yml with version 1.1.0.

## 2026-12-17

After 1.0 (unreleased): CI spends Actions minutes only where needed (ADR-0042, `scripts/ci_scope.py`,
`test_ci_scope.py`); MCP resources and prompts (`test_mcp.py` +4, e2e `test_resources_and_prompts`);
`./olh assistant` covered by `test_assistant_cli.py`. ACCEPTANCE row 19 (MCP) was stale and is ✅.

## 2026-12-15

Release 1.0.0 verified on both profiles in CI (PR #21): lite acceptance (156 e2e passed, 33 full-only skipped; browser
23) and a full-profile dispatch run (`acceptance_profile=full`: 188 e2e passed, Dagster/Marquez and Trino/Spark
suites 24 passed, restart, backup and isolated restore). Fixed on the way: Dagster runs now export one
`pipeline <name>` span with the step spans as children (`test_jobs.py` +2, e2e `test_24_tracing.py` on the full
profile), and acceptance stops the source stack before the isolated restore check (runner memory).

M6 recovery runbook: `docs/runbook.md`; `openlakehouse-api reset-password` (`test_cli.py`); `test_runbook.py` checks
every olh/CLI command, script, compose service, setting, endpoint, pipeline and link the runbook names.

M8 arm64 (ADR-0041): release.yml builds/scans/pushes linux/amd64+linux/arm64; CI `arm64-images` job builds all
images for arm64 under QEMU and smoke-tests the arm64 api image. Local emulation was not available in the
sandbox; the CI job is the evidence. Base images and lock checked for arm64 (Marquez is amd64-only).

M4 PyTorch + GPU (ADR-0040): `pytorch-mlp` family (`torch_mlp.py`, model-from-code `torch_pyfunc.py`), torch 2.15.0
CPU wheels, `/api/ml/status` `compute`, Models page line, `./olh gpu enable|disable|status` +
`docker-compose.gpu.yml` + `OLH_TORCH_INDEX` build arg. Unit: ml (+5), `test_gpu_compose.py` (4); e2e
`test_10_ml.py::test_pytorch_family_trains_reproducibly_registers_and_serves`. Not run on real GPU hardware.

M6 SCIM + single logout (ADR-0039): `routers/scim.py` (Users/Groups, roles via `OLH_OIDC_ROLE_MAP`), per-user
session epoch (`sep` claim), `POST /api/auth/logout`, `POST /api/auth/oidc/backchannel-logout`; migration
`b5d7f9a1c3e6`. Unit `test_scim.py` (7), `test_oidc.py` (+4), web `auth.test.tsx`; e2e `test_25_scim_logout.py`
(Keycloak realm fixture has the back-channel URL; verified locally that Keycloak 26.8.2 admin logout posts a
logout token our validator accepts).

M6 OpenTelemetry tracing (ADR-0038): `openlakehouse.tracing`, spans for requests, DuckDB, pipeline runs/steps,
Polaris via propagated context; `./olh tracing enable` (Jaeger 2.23.0). Unit `test_tracing.py` (6); e2e
`test_24_tracing.py` against the Jaeger fixture (acceptance sets `OLH_OTEL_ENDPOINT`).
Polaris 1.9.1 (PR #18), Postgres 17.12/RustFS 1.0.7 (PR #17), vulnerability scanning (PR #16) merged.

M6 vulnerability scanning (ADR-0037): `scripts/vuln_scan.py` (pip-audit, npm audit, Grype) in CI and the release
workflow; the first scan's fixable findings were all fixed (lock upgrades, MLflow 3.18.1, React Router
8.5.4, newer bases plus OS updates at build); 4 reviewed exceptions. Locally: deps clean; api, web, notebooks and
mlflow images pass. Tests: `apps/api/tests/test_vuln_scan.py` (10).
Online model serving (ADR-0036) merged (PR #15, 3d9822f; CI e2e 147 passed).

M4 online model serving (ADR-0036): `POST /api/ml/models/{name}/predict` (instances or feature-table lookup as
the caller), Models page "Try a model". Unit `packages/ml/tests/test_serving.py` (11), `test_ml.py` (+3), web
`Models.test.tsx`; e2e `test_10_ml.py::test_online_predictions_match_batch_inference`.

**Latest:** `main` holds all platform work (PR #1 merged). SQL models (ADR-0026, PR #3 merged): dbt-style SELECT
models per project with `{{ ref() }}`, DAG builds through the `sql_models` pipeline, data tests before write, full
refresh and incremental (append / merge on `unique_key`) materialization, Transforms page. GitHub Actions run on
504d9b9, lite acceptance: unit 642 passed; e2e 117 passed, 32 skipped (incl. `test_14_sql_models.py` 5 of 5);
browser 21 passed, 1 skipped (incl. `test_transforms.py`); fingerprint, restart, isolated restore 2+2+2.
Table-change triggers (ADR-0027, PR #4) merged: acceptance on 3e8a8a1, e2e 118 passed (incl. `test_15_table_triggers.py`).
Prometheus metrics (ADR-0028, PR #5) merged: acceptance on 47dd49c, unit 651, e2e 119 passed, 33 skipped
(`test_16_metrics.py` access test passed; the Prometheus scrape test is full-profile only, so its gate stays 🟡).
M8 release engineering (ADR-0029): CONTRIBUTING, CODE_OF_CONDUCT (Contributor Covenant 2.1), refreshed SECURITY,
CHANGELOG, issue/PR templates, tag-driven `release.yml` (GHCR images with SBOM and provenance), `scripts/release_check.py`
(also run in CI with `scripts/supply-chain.sh`), `OLH_IMAGE_PREFIX` to deploy published images (docs/releasing.md).
Tests: `apps/api/tests/test_release.py` (6). No release tagged yet.
Release engineering merged (PR #6, 96df176, CI green).
M7 workspace assistant (ADR-0030): SQL editor Ask panel, `/api/assistant/{status,sql,explain}`, opt-in Ollama via
`./olh assistant enable`. Unit 15 (`test_assistant.py`), web 5 (`Assistant.test.tsx`); e2e `test_17_assistant.py`
and browser `test_assistant.py` run in acceptance against the scripted model fixture. Real model: Ollama 0.40.18 +
qwen2.5-coder:1.5b on CPU answered 3 of 3 questions correctly (`test_assistant_model.py`, 14 s, 2026-12-14).
Assistant merged (PR #7, f862a90): CI e2e 123 passed incl. `test_17_assistant.py` 4/4, browser 22 incl. `test_assistant.py`.
M2 file-arrival triggers (ADR-0031): schedules with `watch_path` run once per new landing file. Unit 6
(`test_file_triggers.py`), web 1 more (`Schedules.test.tsx`), e2e `test_18_file_triggers.py`.
File-arrival triggers merged (PR #8, 5fca477): CI e2e 124 passed incl. `test_18_file_triggers.py`.
M6 single sign-on (ADR-0032): OIDC code flow + PKCE, groups → roles, just-in-time accounts, login page button.
Unit 18 (`test_oidc.py`, incl. a real Keycloak 26.8.2 run), web 6 (`Login.test.tsx`), e2e `test_19_sso.py` against
the Keycloak test realm in acceptance.
SSO merged (PR #9, bc147ea): CI e2e 129 passed incl. `test_19_sso.py` 5/5.
M4 feature views and training sets (ADR-0033): `/api/features/*`, `build_training_set`, Features page. Unit 27
(`test_training_sets.py` 16, `test_features.py` 11), web 4 (`Features.test.tsx`), e2e `test_20_features.py`,
browser `test_features.py`.
Feature views merged (PR #10, 213b0bf): CI e2e 132 passed, browser 23.
MySQL e2e: `mysql:8.4.9` fixture seeded by `infra/compose/fixtures/mysql-init.sql`, `tests/e2e/test_21_mysql.py`;
connector unit test against the real server passed locally (`OLH_CONNECTORS_TEST_MYSQL`).
M2 catalog environments (ADR-0034): dev and test Polaris catalogs next to prod; runs, schedules, backfills, SQL
(DuckDB) and the Data Explorer per environment; `<env>:ns.table` lineage/quality names; `POST /api/catalog/promote`.
Unit 12 (`test_environments.py`), web 6 (`Environments.test.tsx`), e2e `test_22_environments.py`.
M6 per-user catalog principals (ADR-0035): `olh_u_<id>` per user/service account, sessions scoped to one principal
role, revoke on downgrade, delete on disable, `GET /api/catalog/principals`. Unit 9 (`test_principals.py`), e2e
`test_23_principals.py`.
Next candidates: model serving.

## Earlier state (2026-12-04)

**Latest:** M7 part 1 (ADR-0025): read-only MCP server at `/api/mcp` and a Settings → API tokens page; CI acceptance
now runs green on GitHub (hosted runner disk freed before image builds). Branch `claude/project-thread-hhnd6l`, PR #2
(stacked on PR #1). GitHub Actions run 67ee1d7, lite acceptance: unit 592 passed; e2e 112 passed, 32 skipped
(incl. `test_13_mcp.py` 4 of 4); browser 20 passed, 1 skipped (incl. `test_tokens.py`); fingerprint, restart and
isolated restore 2+2+2. Web: 96 vitest passed.

## Earlier state (2026-11-20)

**Milestone:** M6 part 1 (governance and operations, ADR-0024) accepted on lite and full on 2026-11-20: service
accounts and API tokens, a local-CA TLS front door on every browser origin, scheduled encrypted backups with isolated
restore, and supply-chain checks (SBOM, licence policy, secret scan). Remaining M6 items are listed in ROADMAP.
Earlier milestone status follows.

**Previous milestone:** M5 part 1 (Numerai Classic, ADR-0023) accepted on 2026-10-20 (lite and full); Signals, Crypto and markets research are follow-ups. M0 complete except CI execution (no remote repository yet); M1 complete; M2 in
progress (lite orchestration, Pandera contracts, connectors and the full profile with Dagster +
Marquez done and accepted); M3 done (Trino + Spark engines, marimo notebooks, dashboards and table maintenance accepted); M4 in progress (MLflow, training, batch inference, Models page accepted on lite and full; PyTorch/GPU and feature framework remain).

### Verified
- M5 part 1, Numerai Classic domain (2026-10-20, ADR-0023): `domains/numerai` (`openlakehouse-numerai`) with
  `numerai_medallion` (synthetic Numerai-shaped rows → Bronze → Silver with quarantine, de-duplication and Pandera
  contract → per-era rank features in Gold) and `numerai_submit`, which is refused on every path: disabled unless
  `OLH_NUMERAI_SUBMISSIONS_ENABLED` is on, and even then no upload client exists. Training and batch scoring reuse the
  M4 pipelines. `OLH_NUMERAI_SUBMISSIONS_ENABLED` defaults to off. Acceptance, lite (`/tmp/claude-0/acc-m5-lite.log`):
  exit 0; unit 513 passed; e2e 95 passed + 32 skipped (full-profile-only suites and the first, pre-fingerprint persistence
  pass); browser 19 passed + 1 skipped (Trino UI, full only); fingerprint 2, restart 2, isolated restore 2. Acceptance,
  full (`/tmp/claude-0/acc-m5-full.log`): exit 0; unit 513 passed; e2e 126 passed + 1 skipped (the first persistence
  pass before the fingerprint exists; the same test passes three times later); spark-submit
  `OLH_ENGINE_CHECK rows=1041 symbols=12`; browser 20 passed; fingerprint 2, restart 2, isolated restore 2. M5 tests in
  both runs: `tests/e2e/test_11_domains.py` 13 passed, `tests/browser/test_domains.py` 1 passed. Unit: 50 Numerai tests
  (`domains/numerai/tests`). Known gaps: Signals, Crypto and markets research not started; Numerai live ingestion with
  user-supplied credentials not implemented; no submission client, by design; Gold is rebuilt in full each run.
- M4 ML lifecycle (2026-10-17, ADR-0022, branch `m4-wip`, not pushed): MLflow 3.17.1 server (own image, hashed
  requirements, job runner off, non-root, read-only, no published port, internal `ml` network), Postgres `mlflow`
  backend, artefacts proxied to `s3://lakehouse/mlflow/` as the prefix-scoped RustFS user `olh-mlflow`; ML origin on
  port 8083 behind nginx `auth_request` (viewer reads, engineer writes, gateway/secrets/assistant denied); `packages/ml`
  with `train_tabular` (sklearn-linear, random-forest, LightGBM, XGBoost-CPU, CatBoost; embargoed time split; IC per
  date, RMSE, hit rate; Iceberg dataset + snapshot lineage; deterministic; `challenger` alias; snapshot tag
  `ml_<model>_v<n>`) and `batch_inference` (`@champion` to `gld_ml.predictions_<model>`); point-in-time join helper;
  `/api/ml/*` with audited engineer-only promotion; Models page (`nav-models`); `train-and-compare` notebook template.
  Tests: unit `packages/ml` 58 passed, `apps/api` 302 passed (ML 29), SDK + notebooks 28 passed; web vitest 94
  passed, tsc + build OK; `tests/e2e/test_10_ml.py` 17 passed; `tests/browser/test_models.py` 2 passed.
  `scripts/acceptance.sh` lite exit 0 (`/tmp/claude-0/acc-m4-lite.log`): unit 463 passed, e2e 82 passed + 32 skipped,
  browser 18 passed + 1 skipped (reason in the log), fingerprint 2, restart 2, isolated restore 2. Full
  (`OLH_ACC_PROFILE=full scripts/acceptance.sh`, exit 0, `/tmp/claude-0/acc-m4-full.log`): unit 463, e2e 113 passed +
  1 skipped (reason in the log), Spark batch check `rows=1041 symbols=12`, browser 19 passed, 2 + 2 + 2.
  Image sizes (dev builds, `docker images`): `openlakehouse/mlflow` 1.36 GB, `openlakehouse/api` 2.37 GB (about 0.6 GB
  of it ML libraries), `openlakehouse/notebooks` 1.04 GB, `openlakehouse/web` 93 MB. Memory: MLflow container
  565-637 MiB under the 1 GiB limit in a dev stack; a full per-container peak sample was not recovered (see
  docs/operations.md). Known gaps: GPU/CUDA images and PyTorch adapter not built; feature framework does not yet use
  the PIT helper across sources; MLflow UI writes are not in the platform audit log (only nginx denials are).
- M3 part 3, dashboards + table maintenance (2026-10-11, ADR-0020, ADR-0021): native dashboards (SQL/saved-query
  widgets, KPI/line/area/bar/scatter/table with Apache ECharts 6.1.0, typed `$param`s bound by DuckDB/Trino, refresh
  with the caller's role and SQL guard, Postgres result cache with TTL, optional cron refresh as the owner, Markets
  overview template on demand, Dashboards page) and the `table_maintenance` pipeline (snapshot expiry, orphan cleanup
  with a 72 h window / 1 h floor, compaction via pyiceberg overwrite in lite and Spark `rewrite_data_files` in full,
  dry run by default, engineers only, Data Explorer Maintenance tab). Also: `PATCH /sql/saved/{id}`; connection
  name/host/header validation uses `fullmatch` (trailing-newline bug). Lite `scripts/acceptance.sh` exit 0 (log
  `/tmp/claude-0/acc-m3p3-lite.log`): 375 unit, e2e 65 passed + 32 skipped (incl. 10 in `test_09`; the Trino widget
  test is full-only), browser 16 passed + 1 skipped (incl. 2 dashboard tests), fingerprint/restart/restore 2+2+2.
  `OLH_ACC_PROFILE=full scripts/acceptance.sh` exit 0 (`/tmp/claude-0/acc-m3p3-full.log`): 375 unit, e2e 96 passed
  + 1 skipped (all 11 of `test_09`, compaction on Spark), spark-submit check, browser 17 passed, 2+2+2. Web: 89
  vitest passed. Known gaps: results cache not keyed by role (fine while all roles read the same catalog; revisit
  with per-user grants, M6); lite compaction is memory-bound (20 M rows/commit) and leaves an empty intermediate
  delete snapshot for time travel; viewers cannot refresh; Superset not integrated.
- M3 part 2, notebooks (2026-10-11, ADR-0019): marimo 0.25.1 in a hardened `notebooks` container (lite
  profile, internal-only network, non-root, read-only rootfs), editor on a separate notebook origin
  (`OLH_NOTEBOOK_PORT`, default 8082) behind nginx `auth_request` with an HttpOnly `olh_nb` notebook token
  (capped at engineer), notebook files per project via the API (viewer+ list/read/run, engineer+
  create/save/rename/delete/edit), headless runs as the caller, `gold-features` template, Notebooks page.
  Lite `scripts/acceptance.sh` exit 0: 316 unit, e2e 55 passed + 31 skipped (incl. 8 in `test_08_notebooks`:
  template run returns the Gold row count as engineer and analyst; CTAS from viewer- and analyst-run notebooks
  → 403; notebook tokens capped below admin; RBAC + path traversal names; unauthenticated/bogus/API-token
  requests and websocket upgrade on `/notebooks/` → 401; marimo/agent ports unreachable), 14 browser + 1
  skipped (incl. 2 notebook tests: create, open and render the template in the editor; viewer can run but not open or edit), restart, backup, isolated
  restore (notebooks in the fingerprint). `OLH_ACC_PROFILE=full scripts/acceptance.sh` exit 0: 316 unit, e2e 85
  passed + 1 skipped, 15 browser, restart, isolated restore. Notebook container peak 290 MiB (lite) / 296 MiB
  (full); lite stack peak ~1.6 GiB. Known gaps: one shared kernel container (no per-user isolation, kernels can
  read the marimo server token), JupyterLab not built, Spark not available in notebooks.
- M3 part 1, Trino + Spark (2026-10-11, ADR-0018): `OLH_ACC_PROFILE=full scripts/acceptance.sh` exit 0
  with 269 unit, e2e 77 passed + 1 skipped (all earlier suites + 24 in `test_07_engines`: Trino via
  the API matches DuckDB on Gold; Spark create/append/schema evolution read by DuckDB and Trino;
  Trino CTAS + INSERT read by Spark and DuckDB; DuckDB + PyIceberg writes read by Spark and Trino;
  time travel by snapshot id agrees in all three; writes through Trino's and Spark's read-only
  catalogs rejected by Polaris/vended credentials; Trino ACL; Spark Connect token; API guard for
  viewer/analyst/engineer; denials audited; cancellation), Spark batch job via `./olh spark-submit`
  (`OLH_ENGINE_CHECK ... rows=1041 symbols=12`), 13 browser (incl. `test_sql_editor_on_trino`),
  restart, backup and isolated restore. Default lite `scripts/acceptance.sh` afterwards: exit 0 with
  269 unit, e2e 47 passed + 31 skipped (persistence compare + 6 full-profile + 24 engine tests), 12
  browser + 1 skipped (Trino UI), restart, isolated restore. Web: 74 vitest passed. Peak memory with
  Trino + Spark: ~4.3 GiB containers (docs/operations.md). Known gaps: `DROP TABLE` via Trino fails
  (Polaris purge disabled), export runs on DuckDB only, Trino cert self-signed, Spark not yet in
  notebooks/UI, Trino service users shared per role.
- Full profile (2026-10-11, ADR-0017): `OLH_ACC_PROFILE=full scripts/acceptance.sh` exit 0 with 176
  unit, e2e 53 passed + 1 skipped (all lite suites unchanged + 6 in `test_06_full_profile`: manual,
  cron-fired and automatic-retry runs execute as Dagster runs and Dagster's GraphQL reports
  SUCCESS/FAILURE; a direct Dagster launch of a finished run is refused; Marquez lists the
  `openlakehouse` jobs, the Iceberg datasets and the brz→slv→gld edges), 12 browser, restart, backup
  and isolated restore. Default lite `scripts/acceptance.sh` re-run afterwards: exit 0 with 176 unit,
  e2e 47 passed + 7 skipped (persistence compare + the 6 full-profile tests), 12 browser, restart,
  isolated restore. Dagster 1.13.26 (dagster-postgres 0.29.26) and Marquez 0.51.1 (still the newest
  image). Peak memory measured: ~2.2 GiB containers for the full stack (docs/operations.md).
- Connectors UI (2026-10-11): Connections page (write-only secrets, test, delete guard) and an
  Ingest data flow (SQL/REST/file, landing upload, run now or save as schedule). Acceptance exit 0:
  153 unit, e2e 47 passed + 1 skipped, 12 browser, restart and isolated restore.
- M2 ingestion connectors (2026-10-11, ADR-0016): `scripts/acceptance.sh` exit 0 with 153 unit,
  e2e 47 passed + 1 skipped (incl. 14 in `test_05_connectors`: Postgres append → incremental →
  merge, REST page-number/cursor/Link-header/offset + bearer connection, landing CSV/Parquet uploads,
  JSONL over HTTP, schema-drift warning, RBAC and secret non-disclosure in responses/logs/errors/audit),
  9 browser, restart, backup and isolated restore. `packages/connectors` registers `ingest_sql`,
  `ingest_rest`, `ingest_file` (dlt 1.31.0 for extraction only; writes through the writer catalog).
  MySQL is unit-tested only (no MySQL service in the stack).
- M2 increment (2026-10-11): `scripts/acceptance.sh` exit 0 with 76 unit, e2e 33 passed + 1 skipped
  (includes `test_04_orchestration`: retries with back-off, cancelling a pending retry, manual
  retry, cron schedule fires and never overlaps, pause/trigger, backfill windows run in order,
  validation/RBAC), 9 browser (incl. schedules + backfill UI), restart and isolated restore.
- Lite scheduler (ADR-0015): cron with time zones/DST, retries, backfills, cancel of queued runs.
- Pandera contracts on Silver (`slv_markets.ohlcv_daily`) and Gold features, recorded rule by rule
  as quality results; Gold is written only after its contract passes.
- `scripts/acceptance.sh` passes end to end from scratch (exit 0, 2026-10-11): unit tests →
  fresh deploy (separate `olh-acc` project) → e2e + security → browser → data fingerprint →
  full restart + fingerprint compare → `scripts/backup.sh` → `scripts/restore.sh` into an
  isolated `olh-acc-restore` stack (own network, ports, volumes) + fingerprint compare.
- Counts in that run: 53 unit passed; e2e 25 passed, 1 skipped (the persistence compare, which
  only runs once a fingerprint exists); browser 7 passed; fingerprint/restart/restore 2+2+2 passed.
- Fresh deploy of postgres 17.11 + RustFS 1.0.1 + Polaris 1.8.0 (JDBC) + API + web via Docker
  Compose (`./olh up`), with health-ordered startup and idempotent bootstrap.
- e2e covers: health, auth, project, namespace, Bronze→Silver→Gold pipeline, Silver validity,
  SQL, incremental watermark run, time travel, idempotent re-run, PyIceberg-vs-DuckDB cross-read,
  lineage/quality/OpenLineage, profile/search, CSV/Parquet export, overview/capabilities, and
  9 security tests bypassing the UI (RBAC, SQL write attempts, engine escape hatches, audit,
  disabled users, reader principal vs Polaris REST, bad catalog creds, anonymous S3, vended
  credential scope).
- RustFS STS credential vending through Polaris works: vended read credentials can read the
  table prefix only and cannot write (test_02_security).
- Polaris root credentials no longer appear in bootstrap logs (passed via file).

### Fixed during acceptance
- api `env_file` now follows `OLH_ENV_FILE` so isolated stacks use their own secrets.
- Postgres healthcheck uses TCP against the `polaris` DB, so Polaris bootstrap no longer races
  the init-script temporary server.
- Fingerprint is recorded after browser tests (which create projects/runs).

### Next (priority order)
1. M4 follow-ups: GPU detection + CUDA images, PyTorch adapter, feature pipeline framework using
   `openlakehouse_ml.features`, model serving.
2. Push to the GitHub repository once the owner names it; enable CI.
2. M2 remaining: MySQL e2e; CDC/streaming; event sensors (landing files, upstream commits — creating
   control-plane runs, ADR-0017); dev/test/prod catalogs; SQL transformation ADR. Full-profile
   follow-ups: Dagster asset view of plugin outputs; backups of the dagster/marquez databases (not
   needed for recovery today); a browser test for the run → Dagster link.
3. M3: notebooks follow-ups (per-user kernels/JupyterHub with OIDC in M6, Spark in notebooks); optional Superset 6.1;
   dashboard follow-ups (drag-and-drop layout, cache keyed by principal with per-user grants); decide on Polaris
   drop-with-purge (Trino DROP TABLE); export via Trino.

### Blockers / environment notes
- No GitHub repository attached yet; waiting for the owner to choose one. Everything is
  committed locally in `/home/user/openlakehouse` (git).
- Build sandbox has no GPU; GPU paths will be validated on the reference workstation.
- Sandbox egress uses a TLS-intercepting proxy: `.env` sets `OLH_BUILD_CA_BUNDLE`.

## History
- 2026-11-20 — M6 part 1 (ADR-0024) accepted. `scripts/acceptance.sh` lite and full exit 0 from scratch.
  Lite: unit 578 passed; end-to-end 108 passed, 32 skipped; browser 19 passed, 1 skipped; persistence 2+2 passed;
  isolated restore 2 passed. Full: unit 578 passed; end-to-end 139 passed, 1 skipped; Spark check rows=1041; browser
  20 passed; persistence 2+2 passed; isolated restore 2 passed. The governance suite (`test_12_governance.py`) passed
  13 of 13 in both profiles.
  Fixed during acceptance: `/api/` on the application origin carried no security headers (now `api-headers.conf`);
  the notebook and MLflow health probes lacked HSTS; the isolated restore extracted the notebook archive without
  `-z`; in the full profile `platform_backup` ran on Dagster, which has no notebook agent, so the backup archived
  zero notebooks (now `CONTROL_PLANE_PIPELINES`); the browser suite's `SSL_CERT_FILE` was overridable by the host.
- 2026-10-11 — M0 research (component matrix, licensing, 14 ADRs) and M1 slice implemented.
  Fixes found on the way: Polaris ≥1.8 JDBC needs `currentSchema`; pyiceberg partitioned writes
  need `pyiceberg-core`; DuckDB extensions must be baked into the image (no runtime downloads).
