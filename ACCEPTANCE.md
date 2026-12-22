# Acceptance gates

A gate passes only when its automated test passes on a fresh deployment. Service start-up or a
screenshot is never evidence. Test locations are relative to the repo root.

## Required end-to-end demonstration (master prompt §14)

| # | Step | Status | Automated by |
|---|---|---|---|
| 1 | Deploy from a fresh checkout | ✅ | `scripts/acceptance.sh` (`./olh init && ./olh up`) |
| 2 | Sign into the unified interface | ✅ | `tests/browser/test_ui.py::test_login_and_navigate` |
| 3 | Create a project | ✅ | `tests/e2e/test_01_slice.py::test_create_project`, browser test |
| 4 | Register a catalog and schema | ✅ | `test_register_schema` (namespace); dev/test catalogs next to prod created by bootstrap, namespaces per environment: `tests/e2e/test_22_environments.py::test_dev_only_table_and_namespace_creation` |
| 5 | Ingest a synthetic stock-market dataset | ✅ | `test_run_medallion_pipeline` |
| 6 | Commit raw data into Bronze Iceberg tables | ✅ | `test_bronze_silver_gold_tables_exist` |
| 7 | Clean and transform into Silver | ✅ | `test_silver_is_clean` |
| 8 | Generate reusable Gold features | ✅ | `test_bronze_silver_gold_tables_exist`, `domains/markets/tests/test_features_sql.py` |
| 9 | Query the resulting dataset in SQL | ✅ | `test_sql_query_gold`, browser test |
| 10 | Open the dataset in a Python notebook | ✅ | Lite + full: `tests/browser/test_notebooks.py::test_create_open_and_render_template_notebook` (create from the template on the Notebooks page, open the marimo editor on the notebook origin, rendered Gold row count/table/Altair chart computed as the signed-in user), `tests/e2e/test_08_notebooks.py::test_template_notebook_runs_sql_on_gold_as_the_caller` (headless run returns the Gold row count) |
| 11 | Run the query through an independent engine | ✅ | Full profile: `tests/e2e/test_07_engines.py::test_trino_is_listed_and_reads_gold_like_duckdb` (Trino via the API = DuckDB on Gold), `test_time_travel_by_snapshot_id_agrees` (DuckDB, Trino, Spark), `scripts/acceptance.sh` Spark batch job (`./olh spark-submit`), `tests/browser/test_ui.py::test_sql_editor_on_trino`; lite: `test_second_engine_reads_same_table` (PyIceberg/Arrow vs DuckDB) |
| 12 | Schedule a pipeline and inspect execution logs | ✅ | `test_04_orchestration.py::test_cron_schedule_fires_and_does_not_overlap`, `test_run_medallion_pipeline`, `tests/browser/test_orchestration.py` |
| 13 | Train a baseline ML model | ✅ | Lite + full: `tests/e2e/test_10_ml.py::test_training_tracks_params_metrics_dataset_and_code` (`train_tabular` with LightGBM and sklearn-linear on a Gold snapshot, embargoed time split; params, IC per date/RMSE/hit rate, Iceberg dataset + snapshot id, code hash and prediction hash logged; lineage features → model version), `test_training_requires_engineer`, `packages/ml/tests` |
| 14 | Track and compare in MLflow | ✅ | `test_10_ml.py::test_compare_two_families` (API compare: metrics + differing params), `test_viewer_reads_mlflow_but_cannot_write` (MLflow UI/API through the ML origin), `tests/browser/test_models.py::test_models_page_compare_and_promote` (Models page compare view; MLflow UI opens on the ML origin and lists the model) |
| 15 | Register the model | ✅ | `test_10_ml.py::test_versions_registered_as_challenger` (versions + `@challenger`, feature table/snapshot tags), `test_training_snapshot_is_tagged_so_expiry_keeps_it`, `test_promotion_is_engineer_only_and_audited` (`@champion`, audited), browser `test_models_page_compare_and_promote` / `test_viewer_sees_models_but_cannot_promote` |
| 16 | Execute batch inference | ✅ | `test_10_ml.py::test_batch_inference_appends_predictions_with_model_version` (`@champion` scores the training snapshot; row count via `/api/sql/execute` = feature rows; model version, alias, run id, snapshot id recorded; lineage features + model → predictions), `test_retraining_on_the_same_snapshot_reproduces_metrics_and_predictions` |
| 17 | Display results in a dashboard | ✅ | Lite + full: `tests/browser/test_dashboards.py::test_template_dashboard_renders_charts_and_refreshes` (Markets overview template created on demand; 4 KPIs, line and bar charts drawn on canvas with data, volatility table; Refresh updates the stamp; a symbol parameter narrows every widget), `test_build_a_widget_in_the_ui_and_viewer_reads_it`; `tests/e2e/test_09_dashboards_maintenance.py::test_template_refresh_matches_direct_sql` (widget results = direct SQL on Gold) |
| 18 | Inspect table and pipeline lineage | ✅ | `test_lineage_and_quality`; full profile also in Marquez: `test_06_full_profile.py::test_marquez_has_jobs_datasets_and_lineage` |
| 19 | Query platform metadata through MCP | ✅ | `tests/e2e/test_13_mcp.py` (handshake, role-filtered tools, namespaces/tables/describe/lineage/preview, read-only SQL, writes refused, bad tokens 401, `olh://` resources and role-filtered prompts); `apps/api/tests/test_mcp.py` |
| 20 | Restart the platform and verify persistence | ✅ | `scripts/acceptance.sh` → restart → `tests/e2e/test_03_persistence.py` |
| 21 | Restore from a backup in an isolated environment | ✅ | `scripts/acceptance.sh` → `scripts/backup.sh` + `scripts/restore.sh` → `test_03_persistence.py` against the restored stack |
| 22 | Reject an unauthorised operation | ✅ | `tests/e2e/test_02_security.py` (API, SQL, catalog, object storage) |

## Additional gates
| Gate | Status | Test |
|---|---|---|
| Notebook code cannot write with a viewer/analyst role (CTAS → 403 from the API) | ✅ | `test_08_notebooks.py::test_notebook_code_cannot_write_with_a_non_writer_role[viewer,analyst]`, `tests/browser/test_notebooks.py::test_viewer_can_run_but_not_open_or_edit` |
| Notebook tokens capped below admin; cannot mint sessions or runs | ✅ | `test_08_notebooks.py::test_notebook_tokens_are_capped_below_admin`, `apps/api/tests/test_notebooks.py` |
| Notebook origin denies unauthenticated access (incl. websocket); marimo/agent ports unreachable from the platform network | ✅ | `test_08_notebooks.py::test_notebook_origin_requires_a_notebook_session`, `test_marimo_and_agent_ports_are_not_reachable_from_the_platform_network` |
| Notebook names / path traversal / planted symlinks rejected | ✅ | `test_08_notebooks.py::test_notebook_rbac_and_names`, `apps/api/tests/test_notebooks.py`, `packages/notebooks/tests/test_store.py` |
| Notebooks survive restart, backup and isolated restore | ✅ | `test_03_persistence.py` fingerprint (notebook names + content hashes) in `scripts/acceptance.sh` |
| Dashboards: viewers view cached results only (no edit/refresh); analysts refresh with their own role and cannot edit others' dashboards | ✅ | `test_09_dashboards_maintenance.py::test_viewer_can_view_but_not_edit_or_refresh`, `test_analyst_cannot_edit_an_engineers_dashboard_but_refreshes_with_own_role`, browser `test_build_a_widget_in_the_ui_and_viewer_reads_it` |
| Dashboards: write SQL rejected at save and at refresh (also via a saved query changed later), denial audited; parameters bound, injection harmless (DuckDB and Trino) | ✅ | `test_09_dashboards_maintenance.py::test_writes_are_rejected_at_save_and_at_refresh`, `test_parameter_injection_is_harmless`, `test_trino_widget_binds_parameters` (full), `apps/api/tests/test_dashboards.py` |
| Table maintenance: engineer-only, validated, dry run changes nothing; expiry keeps 5 snapshots and the data; compaction reduces files (pyiceberg lite, Spark full) with data and old snapshots unchanged; planted orphan kept while young, removed after the window, referenced files kept | ✅ | `test_09_dashboards_maintenance.py::test_maintenance_*`, `test_dry_run_*`, `test_expire_*`, `test_compaction_*`, `test_orphan_cleanup_*`, `apps/api/tests/test_maintenance.py` |
| Dashboards survive restart, backup and isolated restore | ✅ | `test_03_persistence.py` fingerprint (dashboard names, widget counts, owners) in `scripts/acceptance.sh` |
| ML: retraining on the same snapshot with the same params reproduces metrics and the test-prediction hash; scoring a snapshot twice gives identical predictions | ✅ | `test_10_ml.py::test_retraining_on_the_same_snapshot_reproduces_metrics_and_predictions`, `packages/ml/tests/test_ml_pipelines.py` |
| ML: MLflow UI denies unauthenticated and forged sessions; platform bearer tokens do not open it and UI tokens do not open the API; viewers cannot write (denials audited); external-call endpoints (gateway, secrets) denied to admins too; MLflow server unreachable from the platform network | ✅ | `test_10_ml.py::test_mlflow_ui_requires_a_platform_session`, `test_platform_tokens_do_not_open_mlflow_and_ui_tokens_do_not_open_the_api`, `test_viewer_reads_mlflow_but_cannot_write`, `test_engineer_writes_through_the_ml_origin_and_external_features_are_denied`, `test_mlflow_server_is_not_on_the_platform_network`, `apps/api/tests/test_ml.py` |
| ML: promotion engineer-only (viewer/analyst 403, notebook tokens 403), audited with the previous version | ✅ | `test_10_ml.py::test_promotion_is_engineer_only_and_audited`, `apps/api/tests/test_ml.py` |
| ML: artefacts under `lakehouse/mlflow/`, written by a prefix-scoped identity (no warehouse/root access), not readable anonymously | ✅ | `test_10_ml.py::test_artifacts_live_under_the_mlflow_prefix_with_a_scoped_identity` |
| ML: point-in-time feature join never uses future or not-yet-available values; label columns refused as features | ✅ | `packages/ml/tests/test_ml_features.py` |
| ML: registered models, aliases and run metrics survive restart, backup and isolated restore | ✅ | `test_03_persistence.py` fingerprint (models) in `scripts/acceptance.sh` |
| Time travel to a previous snapshot | ✅ | `test_incremental_run_and_time_travel` |
| Incremental processing (watermark) and idempotent re-runs | ✅ | `test_incremental_run_and_time_travel`, `test_rerun_is_idempotent` |
| Read-only catalog principal cannot create/drop/commit | ✅ | `test_reader_principal_cannot_modify_catalog` |
| Vended credentials are read-only and path-scoped | ✅ | `test_vended_read_credentials_are_read_only_and_path_scoped` |
| Anonymous object-storage access denied | ✅ | `test_anonymous_object_storage_denied` |
| Engine escape hatches (local files, HTTP, ATTACH, SET, COPY, secrets) blocked | ✅ | `test_engine_escape_hatches_blocked` |
| Disabled users lose access immediately | ✅ | `test_disabled_user_loses_access_immediately` |
| Denials audited | ✅ | `test_denials_are_audited` |
| Two engines write-interoperate on one table | ✅ | Full profile, `tests/e2e/test_07_engines.py`: `test_spark_writes_duckdb_and_trino_read` (create, append, schema evolution), `test_trino_writes_spark_and_duckdb_read` (CTAS + INSERT), `test_duckdb_and_pyiceberg_writes_spark_reads` |
| Writes through an engine's read-only catalog are rejected by Polaris / vended credentials (Trino, Spark) | ✅ | `test_07_engines.py::test_polaris_rejects_writes_through_trino_read_only_catalog`, `test_spark_read_only_catalog_rejected_by_polaris` |
| Trino SQL through the API: same guard rules as DuckDB, denials audited, cancellation | ✅ | `test_07_engines.py::test_api_trino_guard[*]`, `test_api_trino_denials_are_audited`, `test_api_trino_cancel`, `apps/api/tests/test_trino_guard.py` |
| Trino service-user ACL and Spark Connect token enforced | ✅ | `test_07_engines.py::test_trino_access_control_for_service_users`, `test_spark_connect_requires_token` |
| Retries with back-off, backfills, cancellation | ✅ | `tests/e2e/test_04_orchestration.py` |
| Table-change triggers: a new snapshot of a watched table fires the schedule once (trigger `table`); the first check is a baseline; a run's own write to a watched table does not re-fire it; changes during an active run fire after it | ✅ | `tests/e2e/test_15_table_triggers.py`; `apps/api/tests/test_table_triggers.py` |
| File-arrival triggers: each file uploaded to a watched landing folder after the baseline fires exactly one `ingest_file` run with `source` set to it, one at a time, oldest first; non-matching files and files present at the baseline fire nothing; manual run refused | ✅ | `tests/e2e/test_18_file_triggers.py`; `apps/api/tests/test_file_triggers.py` |
| Declarative data contracts (Pandera) block bad Silver/Gold writes | ✅ | `apps/api/tests/test_quality.py`, `domains/markets/tests/test_rules.py`, `test_lineage_and_quality` |
| Deterministic synthetic fixtures | ✅ | `domains/markets/tests/test_synthetic.py` |
| Ingestion connectors: Postgres table/query → Bronze (append, incremental watermark, merge on key) | ✅ | `tests/e2e/test_05_connectors.py::test_ingest_sql_*`, `packages/connectors/tests/test_connectors_sql.py` |
| Ingestion connectors: REST API with page-number, cursor, Link-header and offset pagination; bearer auth | ✅ | `test_05_connectors.py::test_ingest_rest_*` (synthetic fixture API), `test_connectors_rest.py` |
| Ingestion connectors: CSV/Parquet uploads to the landing zone, JSONL over HTTP, additive schema evolution with drift warning | ✅ | `test_05_connectors.py::test_ingest_files_from_landing_and_http`, `test_connectors_files.py` |
| Connection secrets: write-only, encrypted, absent from responses/logs/errors/audit; viewer cannot create | ✅ | `test_05_connectors.py::test_connection_*`, `apps/api/tests/test_connections.py` |
| Full profile: runs execute on Dagster (manual, cron-fired, automatic retry) with the control plane as run of record; Dagster reports SUCCESS/FAILURE | ✅ | `tests/e2e/test_06_full_profile.py` (`OLH_ACC_PROFILE=full scripts/acceptance.sh`), `packages/orchestration-dagster/tests/test_jobs.py` |
| Full profile: a Dagster job refuses a run that is not queued (atomic claim); launch failures and lost Dagster runs are reconciled | ✅ | `test_06_full_profile.py::test_dagster_refuses_a_run_that_is_not_queued`, `apps/api/tests/test_execution.py` |
| Full profile: OpenLineage events exported over HTTP to Marquez (jobs, Iceberg datasets, lineage edges); export failures never fail a run | ✅ | `test_06_full_profile.py::test_marquez_has_jobs_datasets_and_lineage`, `apps/api/tests/test_openlineage_http.py` |
| Full profile: the lite e2e suites (01–05), browser tests, restart, backup and isolated restore pass unchanged | ✅ | `OLH_ACC_PROFILE=full scripts/acceptance.sh` |
| Domain (M5): Numerai medallion on synthetic rows: Bronze equals the generated batch; Silver + quarantine + duplicates = Bronze; quarantine reasons known; Silver contract-clean, one row per (id, era); Gold per-era rank features (tie-aware) and lineage | ✅ | `tests/e2e/test_11_domains.py::test_bronze_holds_exactly_the_generated_batch`, `test_silver_accounts_for_every_bronze_row`, `test_quarantine_records_only_known_reasons`, `test_silver_is_clean_and_one_row_per_key`, `test_gold_features_are_per_era_ranks_and_keep_the_label`, `test_gold_is_listed_with_its_lineage`; `domains/numerai/tests/` |
| Domain (M5): train_tabular on the Numerai Gold table never uses the label as a feature; champion batch scoring covers live eras | ✅ | `test_11_domains.py::test_training_uses_the_gold_features_and_never_the_label`, `test_champion_batch_scoring_covers_live_eras` |
| Domain (M5): Numerai submissions refused: engineer-only, a refused attempt is a failed audited run, malformed names 422 before queueing, refused even with the flag on (no upload client) | ✅ | `test_11_domains.py::test_submission_attempts_are_engineer_only`, `test_submission_is_refused_while_the_flag_is_off`, `test_submission_rejects_malformed_model_names_before_queueing`; `domains/numerai/tests/test_pipeline_and_submission.py` (flag default off; flag on still refused) |
| Domain (M5): Numerai pipelines listed under the `numerai` domain; Pipelines page shows the domain; a viewer cannot start the refused run | ✅ | `test_11_domains.py::test_numerai_pipelines_are_listed_under_their_domain`; `tests/browser/test_domains.py::test_numerai_domain_is_listed_in_the_pipeline_catalog` |
| Domain (M5): committed Numerai-shaped fixture equals the generator output byte for byte; synthetic generator deterministic and covers every injected bad-row kind | ✅ | `domains/numerai/tests/test_tournament_generator.py` |
| MySQL source (8.4): connection test, append + incremental watermark, merge from a query, DECIMAL/DATE/DATETIME/TINYINT types, SELECT-only platform account, secret never in responses or logs | ✅ | `tests/e2e/test_21_mysql.py`; `packages/connectors/tests/test_connectors_sql.py::test_real_mysql_append_incremental_and_merge` (with `OLH_CONNECTORS_TEST_MYSQL`) |

### M2 — SQL models (ADR-0026)
| Gate | Status | Test |
|---|---|---|
| Models with `{{ ref() }}` build in dependency order into Iceberg tables whose contents equal direct SQL; lineage recorded; a rebuild is a new snapshot and the previous build stays readable | ✅ | `tests/e2e/test_14_sql_models.py::test_build_matches_direct_sql_with_lineage_and_time_travel`; `apps/api/tests/test_transform.py::test_build_materializes_in_order_with_lineage_and_snapshots` |
| A failing data test fails the run and leaves the model's table and downstream tables untouched; warn-only tests do not block | ✅ | `test_14_sql_models.py::test_failing_test_leaves_the_table_untouched`; `test_transform.py::test_failing_test_writes_nothing_and_stops_downstream`, `::test_warn_only_tests_do_not_block` |
| Models cannot target pipeline namespaces, overwrite tables they do not own, or contain anything but one SELECT; graphs with cycles or unknown refs are refused at save | ✅ | `test_14_sql_models.py::test_models_cannot_target_pipeline_tables_or_write_sql`; `test_transform.py::test_invalid_graphs_are_refused`, `::test_model_never_overwrites_a_table_it_does_not_own` |
| Incremental models add only new rows on later builds: append, or merge on `unique_key` (update + insert); full refresh rebuilds; duplicate keys in a batch refused before writing | ✅ | `test_14_sql_models.py::test_incremental_model_appends_and_merges_only_new_rows`; `test_transform.py::test_incremental_*` |
| Roles: viewer reads, analyst previews, engineer edits and builds | ✅ | `test_14_sql_models.py::test_roles`; `test_transform.py::test_api_roles` |
| Transforms page: create, preview and build a model | ✅ | `tests/browser/test_transforms.py` |

### M2 — catalog environments (ADR-0034)
| Gate | Status | Test |
|---|---|---|
| dev and test are separate Polaris catalogs next to prod, listed by the API | ✅ | `tests/e2e/test_22_environments.py::test_environments_are_listed`; `apps/api/tests/test_environments.py::test_default_environments_and_catalog_names` |
| A pipeline run in dev writes only to dev: prod snapshots are unchanged and SQL in dev sees the dev data | ✅ | `test_22_environments.py::test_dev_run_leaves_prod_untouched` |
| Lineage and quality of dev runs are recorded as `dev:ns.table`, apart from prod | ✅ | `test_22_environments.py::test_dev_lineage_and_quality_are_scoped`; `test_environments.py::test_scoped_ident_only_prefixes_tables_outside_prod` |
| Unknown environments are refused for SQL, browsing and runs; Trino serves prod only | ✅ | `test_22_environments.py::test_environment_validation`; `test_environments.py::test_sql_environment_check` |
| Promotion copies the current snapshot (create or replace in one commit, schema widened, history kept), records its origin, adds lineage, is audited; analysts refused, engineers into dev/test only, admins into prod | ✅ | `test_22_environments.py::test_promotion`; `test_environments.py::test_promotion_*` |
| Web: environment switcher, promote dialog, run/schedule environment field | ✅ | `apps/web/src/pages/Environments.test.tsx` |

### M4 — feature views and training sets (ADR-0033)
| Gate | Status | Test |
|---|---|---|
| A training set built from two views on the live stack equals an independent SQL as-of join row by row; no value comes from the label day or later with a one-day lag; same-day views and labels pass through unchanged | ✅ | `tests/e2e/test_20_features.py::test_training_set_is_point_in_time_correct`; `packages/ml/tests/test_training_sets.py::test_values_are_the_latest_available_at_each_label_time` |
| A view whose value is the label itself never leaks it (availability lag respected) | ✅ | `test_training_sets.py::test_a_feature_built_from_the_future_never_leaks` |
| `train_tabular` trains on a training set; the label and `__as_of` columns are never inputs | ✅ | `test_20_features.py::test_training_set_is_point_in_time_correct`; `test_training_sets.py::test_train_tabular_takes_a_training_set` |
| Views: engineer-only writes, viewer reads, audited; definitions checked against the table (label-like, non-numeric, missing columns, unknown table refused) | ✅ | `test_20_features.py::test_roles_and_checks`; `apps/api/tests/test_features.py` |
| As-of lookup returns what a training set would use (lag, TTL), analyst+ with own access | ✅ | `test_20_features.py::test_lookup_matches_the_table`; `test_features.py::test_point_in_time_lookup` |
| Rebuilds follow the view definition, keep earlier builds by snapshot, record definition and source snapshots | ✅ | `test_training_sets.py::test_rebuild_follows_the_view_and_keeps_history`, `::test_values_are_the_latest_available_at_each_label_time` |
| Features page: create a view, build a training set, see it listed | ✅ | `tests/browser/test_features.py`; `apps/web/src/pages/Features.test.tsx` |

### M4 — online model serving (ADR-0036)
| Gate | Status | Test |
|---|---|---|
| Online predictions for the champion equal batch inference for the same rows, by instances and by entity lookup from the feature table | ✅ | `tests/e2e/test_10_ml.py::test_online_predictions_match_batch_inference`; `packages/ml/tests/test_serving.py` |
| Viewer refused (403), unknown alias 404, missing or non-numeric features 422; every call audited as `ml.predict` | ✅ | `test_10_ml.py::test_online_predictions_match_batch_inference`; `apps/api/tests/test_ml.py` |
| A promotion is picked up after the alias TTL; loaded models are bounded by an LRU | ✅ | `test_serving.py` |
| Models page: "Try a model" sends instances or a lookup and shows predictions | ✅ | `apps/web/src/pages/Models.test.tsx` |


### M4 — PyTorch and GPU training (ADR-0040)
| Gate | Status | Test |
|---|---|---|
| `pytorch-mlp` trains through `train_tabular` in the stack, records the device, is bit-identical on CPU for a seed, registers and serves online predictions | ✅ | `tests/e2e/test_10_ml.py::test_pytorch_family_trains_reproducibly_registers_and_serves`; `packages/ml/tests/test_ml_models.py::test_training_is_deterministic[pytorch-mlp]` |
| The logged model is code + state_dict + JSON (no pickle), pins torch without the wheel label, and reloads with identical predictions | ✅ | `packages/ml/tests/test_ml_pipelines.py::test_pytorch_model_logs_without_pickle_and_reloads_identically` |
| Hyperparameters validated (device, ranges, unknown names); process-wide torch settings restored; missing values imputed | ✅ | `test_ml_models.py::test_hyperparams_are_validated`, `::test_pytorch_training_restores_process_settings_and_handles_missing_values` |
| GPU detection: `auto` picks CUDA when visible, `cuda` without a GPU is refused; `/api/ml/status` and the Models page report PyTorch, CUDA and GPUs | ✅ | `test_ml_models.py::test_pytorch_device_selection`; `apps/api/tests/test_ml.py`; `apps/web/src/pages/Models.test.tsx` |
| `./olh gpu enable`: the override reserves GPUs for api and dagster-daemon only; the api build takes the CUDA torch index and refuses a non-CUDA result | ✅ | `apps/api/tests/test_gpu_compose.py` |
| Training on real GPU hardware | 🟡 | Not run in CI (no GPU runner); CUDA wheel resolution checked with `uv pip install --dry-run` (2026-12-14) |
### M6 — tracing (ADR-0038)
| Gate | Status | Test |
|---|---|---|
| A SQL request is one trace: the request span (route, user id, role) and a child DuckDB span (type, rows); the query's literal is in no span | ✅ | `tests/e2e/test_24_tracing.py::test_sql_request_is_one_trace_without_sql_text`; `apps/api/tests/test_tracing.py` |
| Catalog requests continue into Polaris' own spans (propagated trace context) | ✅ | `test_24_tracing.py::test_catalog_calls_continue_into_polaris` |
| Pipeline runs are a span with one child per step (status, rows, failed step marked as error) | ✅ | `test_24_tracing.py::test_pipeline_runs_are_traced_with_their_steps`; `test_tracing.py::test_pipeline_run_is_a_span_with_one_child_per_step` |
| Off without `OLH_OTEL_ENDPOINT`; health and metrics probes never traced | ✅ | `test_tracing.py::test_tracing_is_off_without_an_endpoint`, `::test_health_is_not_traced`; `test_24_tracing.py::test_health_probes_are_not_traced` |

### M6 — governance and operations (ADR-0024)
| Gate | Status | Test |
|---|---|---|
| Recovery runbook names only real commands, scripts, services, settings, endpoints, pipelines and links; `reset-password` re-enables a local account, ends its sessions, is audited and refuses SSO accounts | ✅ | `apps/api/tests/test_runbook.py`; `apps/api/tests/test_cli.py` |
| API tokens: shown once and never listed again; viewer token reads but cannot write (403); revoked token 401; a token cannot escalate or manage tokens; lifecycle and refused use audited | ✅ | `test_12_governance.py::test_token_is_shown_once_and_never_listed_again`, `::test_viewer_token_reads_but_cannot_write`, `::test_revoked_token_is_401`, `::test_token_cannot_be_escalated_and_cannot_manage_tokens`, `::test_token_lifecycle_is_audited`; `apps/api/tests/test_tokens.py` |
| TLS: plain HTTP redirects and serves no application; HTTPS validates only against the local CA (the public trust store refuses it); TLS 1.2 or newer; leaf signed by the CA | ✅ | `test_12_governance.py::test_plain_http_redirects_and_does_not_serve_the_app`, `::test_https_validates_against_the_local_ca`, `::test_tls_handshake_uses_tls12_or_newer_and_leaf_is_signed_by_the_ca` |
| HSTS on every HTTPS response: application, API, notebook and MLflow origins | ✅ | `test_12_governance.py::test_hsts_is_sent_on_every_https_origin` (found and fixed a gap: `/api/` carried no security headers) |
| Backups: `platform_backup` runs as a recorded run; a schedule fires it; the archive is encrypted (no plaintext dump) and downloadable by an admin only; traversal names refused by the API and never served as an archive | ✅ | `test_12_governance.py::test_backup_run_is_recorded_and_archive_is_encrypted`, `::test_scheduled_backup_fires_and_is_logged`, `::test_backup_download_is_admin_only`, `::test_backup_names_cannot_traverse`; `apps/api/tests/test_backup.py` |
| Isolated restore of an encrypted archive: persistence fingerprint holds on the restored stack, the running platform is untouched | ✅ | `scripts/acceptance.sh` (backup, `scripts/restore.sh` into `olh-acc-restore`, `test_03_persistence.py`) |
| Metrics: `/api/metrics` serves platform gauges (runs, queue, scheduler, data quality) and HTTP/SQL series by route template to the metrics token and admins only (other roles 403, bad token 401) | ✅ | `tests/e2e/test_16_metrics.py::test_metrics_endpoint_access_and_content`; `apps/api/tests/test_metrics.py` |
| Metrics (full profile): the bundled Prometheus scrapes the API (`up == 1`) and loads the starter alert rules | ✅ | `test_16_metrics.py::test_prometheus_scrapes_the_api` (`OLH_ACC_PROFILE=full scripts/acceptance.sh`; passed in CI 2026-12-15) |
| Per-user catalog principals: interactive requests use the caller's own Polaris principal (readers only `olh_readers`, engineers also `olh_writers`); a reader-scoped session cannot write even when the principal holds both roles; role downgrade revokes, disable deletes; admins list principals without secrets | ✅ | `tests/e2e/test_23_principals.py`; `apps/api/tests/test_principals.py` |
| Supply chain: SBOM of the locked environment, licence policy (AGPL, SSPL, BSL, ELv2 and GPL denied; LGPL reported), secret scan against a reviewed baseline; scanners pinned | ✅ | `scripts/supply-chain.sh` (writes `reports/supply-chain/`) |
| Vulnerabilities (ADR-0037): the Python and web locks have no known vulnerability with a fix; our four images have no fixable high/critical one; exceptions need a reason and an unexpired review date; CI and the release workflow run the scans | ✅ | CI `python` job `scripts/vuln_scan.py deps`, `acceptance` job `scripts/vuln_scan.py images`; `apps/api/tests/test_vuln_scan.py` |

### M6 — single sign-on (ADR-0032)
| Gate | Status | Test |
|---|---|---|
| Sign-in through a real Keycloak: provider groups map to workspace roles (highest wins); the token works on the API | ✅ | `tests/e2e/test_19_sso.py::test_groups_map_to_roles_and_the_token_works`; `apps/api/tests/test_oidc.py::test_real_keycloak` |
| A user without a mapped group is refused; a disabled workspace account is refused until re-enabled | ✅ | `test_19_sso.py::test_user_without_a_mapped_group_is_refused`, `::test_sso_accounts_have_no_password_and_roles_follow_the_idp` |
| SSO accounts have no password login, and admins cannot change their role or password (422) | ✅ | `test_19_sso.py::test_sso_accounts_have_no_password_and_roles_follow_the_idp`; `test_oidc.py` |
| Forged or replayed callbacks, wrong issuer/audience/nonce, expired, unsigned or HS-signed ID tokens, foreign keys and off-site `next` are refused; a local username cannot be taken over | ✅ | `test_19_sso.py::test_a_forged_callback_is_refused`; `apps/api/tests/test_oidc.py` |
| Login page offers "Sign in with …" only when configured, adopts the token from the fragment and scrubs it | ✅ | `apps/web/src/pages/Login.test.tsx` |


### M6 — SCIM provisioning and single logout (ADR-0039)
| Gate | Status | Test |
|---|---|---|
| SCIM creates a user, a mapped group grants its role, the first single sign-on binds the same account; deactivation ends its session at once; delete hides and disables it | ✅ | `tests/e2e/test_25_scim_logout.py::test_provision_bind_on_sso_and_deprovision`; `apps/api/tests/test_scim.py`; `test_oidc.py::test_scim_provisioned_account_is_bound_on_first_sign_in` |
| SCIM needs its own bearer token (404 when off, 401 otherwise, session tokens refused); errors and lists use SCIM formats; local accounts are never visible to or taken over by SCIM | ✅ | `test_25_scim_logout.py::test_scim_requires_its_token`; `test_scim.py::test_disabled_without_token_and_auth_required`, `::test_never_takes_over_local_accounts`, `::test_errors_are_scim_shaped` |
| Roles follow group membership, renames, replacement and deletion (highest mapped role, else the default role, else disabled) | ✅ | `test_scim.py::test_user_lifecycle_and_roles_follow_groups`, `::test_group_rename_replace_and_delete_recompute_roles` |
| Sign out ends every session and notebook token of the user and returns the provider's logout URL for SSO users | ✅ | `test_25_scim_logout.py::test_sign_out_everywhere_returns_the_provider_logout`; `test_oidc.py::test_sign_out_everywhere_ends_sessions_and_returns_end_session_url`; `apps/web/src/lib/auth.test.tsx` |
| Keycloak back-channel logout ends the workspace session; forged, foreign, stale, replayed, nonce-carrying or sid-only logout tokens are refused | ✅ | `test_25_scim_logout.py::test_provider_logout_reaches_the_workspace_over_the_back_channel`; `test_oidc.py::test_backchannel_logout` |
| Admin disable and admin password reset end the user's sessions | ✅ | `test_oidc.py::test_admin_disable_and_password_reset_end_sessions` |
### M7 — workspace assistant (ADR-0030)
| Gate | Status | Test |
|---|---|---|
| A question becomes checked SQL built from the live catalog's schemas; the user runs it with their own role and it returns the same rows as the hand-written query | ✅ | `tests/e2e/test_17_assistant.py::test_suggestion_from_live_catalog_runs_with_the_users_role`; `apps/api/tests/test_assistant.py::test_suggest_sql_sends_schemas_not_rows_and_never_executes` |
| The model receives schemas, never table rows | ✅ | `test_17_assistant.py::test_suggestion_from_live_catalog_runs_with_the_users_role`; `test_assistant.py::test_suggest_sql_sends_schemas_not_rows_and_never_executes` |
| Destructive, multi-statement, unknown-table and table-function suggestions are refused after one repair round; the assistant never executes anything | ✅ | `test_17_assistant.py::test_destructive_suggestion_is_refused_and_nothing_runs`; `test_assistant.py::test_validate`, `::test_invalid_answer_gets_one_repair_round`, `::test_still_invalid_after_repair_is_returned_flagged` |
| Roles (viewer 403, analyst and up), audit, 503 when not configured, 502 on model failure, 429 when busy | ✅ | `test_assistant.py::test_roles_status_and_errors`; `test_17_assistant.py::test_status_and_roles` |
| SQL editor Ask panel: suggest, use in editor, run, explain | ✅ | `tests/browser/test_assistant.py`; `apps/web/src/components/Assistant.test.tsx` |
| A real local model's suggestions execute to the correct answers | 🟡 | `apps/api/tests/test_assistant_model.py` (needs `OLH_ASSISTANT_TEST_URL`; passed 3 of 3 with Ollama 0.40.24 and the small tier `bonsai-2:9b` on CPU, reasoning off, 85 s, on 2026-12-18; not run in CI) |
| Free-first provider chain: local first, cloud only when listed and keyed, fallback on any failure (incl. 429), provider and model reported, reasoning off locally, tool calls passed through | ✅ | `apps/api/tests/test_llm.py`; `test_assistant.py::test_explain_uses_only_referenced_table_schemas` |
| Workspace agent: multi-turn tool loop with the user's role-filtered MCP tools (viewer: no SQL), SQL as the user on the read-only catalog, writes refused, changes only proposed (pipeline runs only after approval in the UI), rows never sent to a cloud fallback unless allowed, bounded steps, audited | ✅ | `apps/api/tests/test_agent.py`; `tests/e2e/test_17_assistant.py::test_agent_answers_with_the_users_read_only_tools`, `::test_agent_only_proposes_a_pipeline_run`; `tests/browser/test_assistant.py::test_agent_chat_answers_and_only_proposes`; `apps/web/src/pages/Agent.test.tsx` |
| A real local model drives the agent to a correct answer | 🟡 | `apps/api/tests/test_agent_model.py` (needs `OLH_ASSISTANT_TEST_URL`; passed with Ollama 0.40.24 and `bonsai-2:9b` on CPU, 2026-12-18; not run in CI) |
| AI-drafted table documentation: draft from metadata only (no rows), unknown columns dropped, nothing written; engineers save table and column descriptions in one metadata commit (no new snapshot), others refused, audited | ✅ | `apps/api/tests/test_describe.py`; `tests/e2e/test_17_assistant.py::test_describe_drafts_from_metadata_and_engineer_saves_it`; `apps/web/src/pages/SchemaDocs.test.tsx` |
| Agent turns stream each tool step before the answer (errors as events) and are saved to conversations private to their owner (continue, reopen with steps and proposals, delete; others get 404) | ✅ | `apps/api/tests/test_agent.py::test_turns_are_saved_per_owner_and_can_be_continued_and_deleted`, `::test_stream_reports_each_step_then_the_saved_turn`, `::test_stream_reports_a_model_failure_as_an_error_event`; `tests/e2e/test_17_assistant.py::test_agent_stream_shows_steps_and_saves_the_conversation`; `apps/web/src/pages/Agent.test.tsx`; `apps/web/src/api/client.test.ts` (SSE parsing) |
| Agents can explain runs and profile tables: `get_run` (viewer: steps, error, last log lines cut to 500 chars), `profile_table` (analyst, reader catalog; results stay on a local model); failed runs link to the Assistant with the question | ✅ | `apps/api/tests/test_mcp.py::test_get_run_returns_steps_and_the_last_log_lines`, `::test_profile_table_is_for_analysts_and_uses_the_reader`; `apps/api/tests/test_agent.py::test_rows_never_go_to_a_cloud_fallback_unless_allowed`; `tests/e2e/test_13_mcp.py::test_run_details_and_profile_for_explaining_runs`; `apps/web/src/pages/Agent.test.tsx` |
| AI-drafted data tests for SQL models: built from query and schemas only, every suggestion validated (types, expression guard, output columns) and de-duplicated, invalid ones reported, analysts and up, nothing saved | ✅ | `apps/api/tests/test_suggest_tests.py`; `tests/e2e/test_17_assistant.py::test_model_tests_are_drafted_from_metadata_and_validated`; `apps/web/src/pages/Transforms.test.tsx` |
| MCP clients sign in with OAuth 2.1 (ADR-0051): 401 names the resource metadata; discovery documents; Client ID Metadata Documents (URL must match, unsafe redirects and private addresses refused, host allow-list) and registration; consent only by a signed-in person; unverified client or redirect never redirected to; PKCE S256; single-use codes (reuse revokes); tokens bound to the MCP resource and refused by the rest of the API; refresh rotation with reuse detection; disconnect, client revocation, sign-out and role changes apply at once | ✅ | `apps/api/tests/test_oauth.py`; `tests/e2e/test_13_mcp.py::test_oauth_sign_in_for_mcp_clients` (through the TLS front door); `apps/web/src/pages/OAuthAuthorize.test.tsx`; `apps/web/src/components/ConnectedApps.test.tsx` |
| MCP write tools only request changes (ADR-0052): opt-in; offered only to OAuth-connected people (never API or session tokens or the workspace agent); `mcp:write` step-up (403 `insufficient_scope`); requests checked when made; nothing changes until the requester approves in the workspace (others cannot see or approve; the agent's token cannot); approval runs the normal route as them with their current role; reject, expiry and a per-person cap | ✅ | `apps/api/tests/test_actions.py`; `tests/e2e/test_13_mcp.py::test_write_tools_only_request_and_the_user_approves`; `apps/web/src/components/AppRequests.test.tsx`; `apps/web/src/pages/OAuthAuthorize.test.tsx` |
| MCP protocol 2026-07-28 (ADR-0053): stateless requests without a handshake (`_meta` version and client capabilities required), `server/discover`, `Mcp-Method`/`Mcp-Name`/`MCP-Protocol-Version` must match the body (base64 values decoded; -32020, nothing runs), unsupported versions get -32022 with the supported list, results carry `resultType`, server info and private cache hints; older clients keep `initialize` | ✅ | `apps/api/tests/test_mcp.py` (`test_modern_*`, `test_routing_headers_must_match_the_body`, `test_legacy_clients_keep_working_beside_modern_ones`); `tests/e2e/test_13_mcp.py::test_stateless_protocol_2026_07_28` |
| Agents request schedules and data tests (ADR-0054): `request_schedule` gets the schedule checks when made (cron, time zone, parameters, unique name) and nothing is scheduled until approval, which creates it as the person; `request_model_tests` adds only new tests that parse and name output columns, and approval appends them through the model save; `list_models` lists models for agents; the Assistant page describes both | ✅ | `apps/api/tests/test_actions.py` (`test_schedule_*`, `test_model_test*`); `tests/e2e/test_13_mcp.py::test_write_tools_only_request_and_the_user_approves`; `apps/web/src/components/AppRequests.test.tsx` |
| Agent evaluations (ADR-0055): `./olh assistant eval` scores the configured model on 7 cases (answers, run diagnosis, pipeline proposal, prompt injection, write refusal) over fake tools on an in-memory lake; the real tools are never called and are restored; failures give a reason; JSON report and `--min-score` exit code | ✅ | `apps/api/tests/test_evals.py`; real model run recorded in `PROGRESS.md` |
| Always-allow rules (ADR-0056): approving a pipeline run with "always allow" lets that app connection start that exact run at once, as the person; other parameters, other connections and other kinds still wait; 6 per hour per rule; only for pipeline runs; rules listed and removable in Settings, ended by disconnecting the app; others cannot remove them | ✅ | `apps/api/tests/test_actions.py` (`test_always_allow_*`, `test_rules_*`, `test_disconnecting_*`, `test_only_pipeline_runs_*`); `apps/web/src/components/AppRequests.test.tsx`; `apps/web/src/components/ConnectedApps.test.tsx` |
| Agent memory (ADR-0057): the agent proposes a note and nothing is saved until the user clicks Remember (session tokens only); saved notes reach later conversations of that user only; the user lists and forgets them; duplicates and more than 50 are refused; eval cases `remember` and `injection` cover it | ✅ | `apps/api/tests/test_agent_memory.py`; `apps/api/tests/test_evals.py`; `apps/web/src/pages/Agent.test.tsx` |
| Agent-drafted SQL models (ADR-0058): only engineers' agents get `propose_model`; drafts with an unknown project, bad or taken name, unknown ref or non-SELECT SQL go back to the model as errors; a valid draft is only proposed, and the engineer creates it with the regular route; eval case `draft_model` checks the SQL runs and is right | ✅ | `apps/api/tests/test_agent_models.py`; `apps/api/tests/test_evals.py`; `apps/web/src/pages/Agent.test.tsx` |
| Agent-drafted dashboards (ADR-0059): analysts and above get `propose_dashboard`; writes, unknown parameters, bad chart specs and chart fields missing from the query go back to the model as errors; queries run read-only as the caller and row values never reach the model; a valid draft is laid out and only proposed, and the user creates it with the regular route; eval case `draft_dashboard` | ✅ | `apps/api/tests/test_agent_dashboards.py`; `apps/api/tests/test_evals.py`; `apps/web/src/pages/Agent.test.tsx` |
| Agents request SQL models and dashboards (ADR-0060): `request_sql_model` and `request_dashboard` reject bad drafts when made; the approval card shows the SQL; nothing exists until the engineer approves, then it is created as them; a name taken while waiting fails with the reason | ✅ | `apps/api/tests/test_actions.py` (`test_a_sql_model_*`, `test_a_model_name_*`, `test_a_dashboard_*`); `tests/e2e/test_13_mcp.py`; `apps/web/src/components/AppRequests.test.tsx` |
| Semantic catalog search: tables ranked by meaning from metadata only, unchanged tables not embedded again, 503 with the reason without a model, global search shows related tables, MCP `find_tables` | ✅ | `apps/api/tests/test_semantic.py`; `tests/e2e/test_17_assistant.py::test_semantic_search_finds_tables_by_meaning`; `apps/web/src/components/GlobalSearch.test.tsx`; `apps/api/tests/test_assistant_cli.py` (pulls the embedding model) |
| A real embedding model finds the right table for plain-language questions | 🟡 | `apps/api/tests/test_semantic_model.py` (needs `OLH_ASSISTANT_TEST_URL`; passed with Ollama 0.40.24 and `qwen3-embedding:0.6b` on CPU, 2026-12-18; not run in CI) |
| `./olh assistant enable` picks the local tier by host RAM and sets the memory limit; tiers or tags by name; `models` lists tiers and fallbacks | ✅ | `apps/api/tests/test_assistant_cli.py::test_enable_without_a_model_picks_the_tier_that_fits_the_host`, `::test_enable_takes_a_tier_or_a_tag_and_keeps_the_choice`, `::test_models_lists_the_tiers_and_this_hosts_pick` |
| Bundled Ollama service via `./olh assistant enable` | 🟡 | `apps/api/tests/test_assistant_cli.py`: enable/pull/disable against a stub docker (settings, profile, model pull, name validation) and the compose model (opt-in, non-root, read-only, unpublished); starting the real container and pulling a model is smoke-tested by hand only (multi-GB download) |

### M8 — release engineering (ADR-0029)
| Gate | Status | Test |
|---|---|---|
| Version strings, release tag and CHANGELOG section must agree before anything is built; mismatches are refused | ✅ | `apps/api/tests/test_release.py::test_tree_is_consistent`, `::test_mismatches_are_reported` |
| The released image list equals the compose file's own images, and every compose reference honours `OLH_IMAGE_PREFIX` and `OLH_VERSION` | ✅ | `test_release.py::test_compose_images_are_prefixable_and_released` |
| Release workflow: triggered only by version tags, verifies before publishing, pushes images with SBOM and provenance, least-privilege permissions | ✅ | `test_release.py::test_release_workflow_gates_and_permissions` |
| arm64 (ADR-0041): every released image builds for linux/arm64 in CI; the arm64 api image runs as aarch64, loads its DuckDB extensions and trains LightGBM/XGBoost/CatBoost/PyTorch; releases push and scan both platforms | ✅ | CI job `arm64-images` (green on PR #20: all images built for arm64; smoke test "arm64 ok", torch 2.15.0+cpu, DuckDB 1.5.6); `test_release.py::test_ci_builds_every_image_for_arm64`, `::test_release_workflow_gates_and_permissions` |
| A release dispatch publishes images and a GitHub release | ✅ | Release 1.1.0 published 2026-12-18 by `release.yml` (run 50332761489: verify, images for amd64 and arm64 with scans, tag `v1.1.0` and the GitHub release) |

## Financial safety gates (apply from M5)
No real-money trading, transfers, staking or live submissions by default; separate paper/live
configuration; explicit permissions; immutable audit records. Tests will assert these defaults.

## How to run
```bash
uv sync                          # dev tools + packages
uv run pytest apps domains packages -q    # unit tests (no services needed)
./olh up                         # deploy
scripts/test-e2e.sh              # e2e + security suites (containerised runner on the platform network)
uv run pytest tests/browser      # browser E2E (needs Chromium; see tests/browser/README)
scripts/acceptance.sh            # everything above + restart + backup/isolated-restore, from scratch
OLH_ACC_PROFILE=full scripts/acceptance.sh   # same on the full profile (Dagster + Marquez) + test_06
```
