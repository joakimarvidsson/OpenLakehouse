# OpenLakehouse control-plane API contract (v0, M1)

The live, authoritative schema is the OpenAPI document served at `/api/openapi.json`
(Swagger UI at `/api/docs`). This file is the human-readable summary used to build
the web UI and SDK in parallel. All paths are under `/api`; all bodies are JSON;
all endpoints except `POST /api/auth/login` and `GET /api/health/live` require
`Authorization: Bearer <jwt>`.

Timestamps are ISO-8601 UTC strings. Errors are `{"detail": "..."}` with the HTTP status
(401 unauthenticated, 403 forbidden, 404 missing, 409 conflict, 422 validation, 400 bad SQL).

## Roles

`admin` > `engineer` > `analyst` > `viewer`.
- viewer: read catalog metadata, run history, dashboards.
- analyst: + run read-only SQL, previews, profiling, saved queries.
- engineer: + run pipelines, create namespaces/projects, write SQL (DML/DDL on lakehouse tables).
- admin: + users, audit log, settings.

## Auth
- `POST /auth/login` `{username, password}` → `{access_token, token_type:"bearer", expires_in, user}`
- `GET /auth/me` → `User = {id, username, display_name, role, disabled, created_at}`

### Service accounts and API tokens (ADR-0024)
Tokens authenticate like a bearer session: `Authorization: Bearer olh_<id>_<secret>`.
- `POST /service-accounts {name, description?}` (engineer+) → `ServiceAccountOut`; `GET /service-accounts`;
  `DELETE /service-accounts/{id}` (engineer+) disables the account and revokes all its tokens.
- `POST /service-accounts/{id}/tokens {name, role, expires_in_days?}` (engineer+) → `TokenCreated` including `token`. The
  plaintext is returned once and never listed again. A token's role is at most the creator's role, and is capped by it
  on every use.
- `GET /tokens` lists metadata only (no secret). `DELETE /tokens/{id}` revokes (204).
- Tokens cannot create or revoke tokens or service accounts. Revoked, expired or disabled tokens get 401.
- Lifecycle is audited (`token.create`, `token.revoke`); refused token use is audited as `auth.token` denied.

## Health / overview / compute / capabilities
- `GET /health/live` → `{status:"ok"}` (no auth)
- `GET /health` → `{status:"ok"|"degraded", services:[{name, status:"up"|"down", detail, latency_ms}]}`
  (also probes the notebook server and MLflow, and in the full profile dagster, marquez, trino and spark, when configured)
  (full profile adds `dagster` and `marquez` entries; they are probed only when configured)
- `GET /overview` → `{services, recent_runs:[Run], tables:[TableFreshness], recent_queries:[QueryHistory], alerts:[{level:"error"|"warning"|"info", message, at, link?}], resources:Compute}`
  - `TableFreshness = {namespace, table, layer:"bronze"|"silver"|"gold"|"platform"|"other", last_updated, current_snapshot_id, total_records}`
- `GET /pipelines/failing?days=30` → `[{pipeline, environment, run_id, error, failed_at, since, failed_runs, explanation}]`: pipelines whose latest finished run failed
- `GET /pipelines/sources` → `[{pipeline, title, description, state:"loaded"|"loading"|"failed"|"not_loaded", blocked, terms, run_id, loaded_at, dashboard_template}]`: the real data
  that can be loaded with `POST /pipelines/{pipeline}/runs`; `blocked` says which setting is missing, `terms` is the address of terms to agree to (ADR-0128)
- `GET /compute` → `{cpu_count, cpu_percent, load_avg:[1,5,15], mem_total, mem_used, disk_total, disk_used, gpus:[{index, name, memory_total, memory_used, utilization}], gpu_note, workers:[{name, kind, status, running}], queue:{running, queued}, limits:{max_concurrent_runs, query_timeout_s, max_result_rows}}`
- `GET /capabilities` → `[{area, feature, status:"implemented"|"partial"|"planned"|"unsupported", milestone, note}]`
  — deployment-dependent rows (Dagster, Marquez, Trino, Spark, Notebooks, MLflow) add `active` and `runtime` (`{configured, reachable, ...}`)
  The UI uses this to mark sections/controls that are not yet available. Deployment-dependent rows
  (`"Dagster execution (full profile)"`, `"Marquez lineage export"`) also carry `active` (enabled in this
  deployment) and `runtime`: Dagster `{executor:"inprocess"|"dagster", configured, reachable, version, url, error}`,
  Marquez `{endpoint, configured, reachable, url, error}` (`reachable` is null when not configured; cached ~10 s).

## Projects
- `GET /projects` → `[Project]`; `Project = {id, name, description, template, created_by, created_at}`
- `POST /projects` `{name, description?, template?}` (engineer+) → `Project`
- `GET /projects/{id}` → `Project`; `DELETE /projects/{id}` (admin) → 204
- `GET /projects/templates` → `[{name, title, description}]`

## Catalog / Data Explorer
- `GET /catalog/namespaces` → `[{name, layer, properties, restricted}]`
- `GET /catalog/restricted-schemas` (engineer+) → `[{name, reason, created_by, created_at, enforced, people}]`; admins add one with
  `PUT /catalog/restricted-schemas/{ns}` `{reason?}` and remove it with `DELETE` (ADR-0086)
- `PUT|DELETE /catalog/restricted-schemas/{ns}/people/{username}` (admin) → the same list: share it with a viewer or analyst, or stop (ADR-0110)
- `PUT|DELETE /catalog/restricted-schemas/{ns}/groups/{id}` (admin) → the same list: share it with a group, or stop. `GET /catalog/groups` (admin)
  → `[{id, name, members}]`, the groups that the identity provider pushed over SCIM (ADR-0114)
- `POST /catalog/namespaces` `{name, properties?}` (engineer+) → `{name, layer, properties}`
  Names must use a layer prefix: `brz_`, `slv_`, `gld_`, `plt_` (or `sbx_` sandbox).
- `GET /catalog/namespaces/{ns}/tables` → `[{namespace, name, layer}]`
- `GET /catalog/tables/{ns}/{table}` → `TableDetail = {namespace, name, layer, location, format_version, table_uuid, schema:[{id, name, type, required, doc}], partition_spec:[{source, transform, name}], sort_order:[...], properties:{}, current_snapshot_id, snapshots:[{snapshot_id, parent_id, timestamp, operation, summary:{}}], total_records, total_files, total_size_bytes, last_updated}`
- `GET /catalog/tables/{ns}/{table}/joins` → `[{column, table, table_column, matches:"one"|"many"}]`, only tables that exist and that the caller may see (ADR-0134)
- `GET /catalog/tables/{ns}/{table}/columns` → `{schema_id, types, built_by_model, earlier:[{schema_id, going_back:[text], blocked}]}` (ADR-0094)
- `POST /catalog/tables/{ns}/{table}/columns` (engineer+) `{schema_id, changes:[{op:"add",name,type,doc?}|{op:"rename",name,to}|
  {op:"widen",name,type}|{op:"drop",name}], accept_uses?}` → `TableDetail`; 409 when the columns changed since `schema_id`, a SQL model builds
  the table, or something uses a renamed or dropped column. `POST .../columns/check` → `{used_by, written_by}`, changes nothing;
  `POST .../columns/restore` `{schema_id, to_schema_id}` → `TableDetail`
- `GET /catalog/tables/{ns}/{table}/preview?limit=100&snapshot_id=` → `ResultSet`
- `GET /catalog/tables/{ns}/{table}/profile` → `{row_count, columns:[{name, type, null_count, distinct_approx, min, max, mean}]}`
- `GET /catalog/tables/{ns}/{table}/quality` → `[{check, status:"passed"|"failed"|"warning", observed, expected, run_id, at}]`
- `GET /catalog/tables/{ns}/{table}/lineage` → `LineageGraph`
- `GET /catalog/tables/{ns}/{table}/column-lineage?column=` → `{table, column, upstream:[ColumnEdge], downstream:[ColumnEdge], unread_models:[]}`,
  `ColumnEdge = {from_table, from_column|null, to_table, to_column, model, project, expression}` or, for a pipeline, `{..., pipeline}` (ADR-0095)
- `GET|POST /metric-definitions`, `PUT|DELETE /metric-definitions/{name}`: `Metric = {name, description, table, expression, filter, time_column|null,
  dimensions:[], lookups?:[{table, on, key, columns:[]}] (ADR-0103), unit, dashboards:[{id, name}], created_by, created_at, updated_by, updated_at}`. Engineers define, everyone reads. 422 says why a definition does not work (ADR-0096)
- `POST /metric-definitions/{name}/query` (analyst) `{by?:[], grain?:day|week|month|quarter|year, since?, until?, filters?:[{column, op, value}], limit?}` →
  `{metric, unit, description, sql, columns, rows, ...}`; 400 when the question does not fit the definition
- `POST /metric-definitions/{name}/explain` (analyst) `{period?, since?, until?, compare?:before|year_before, by?:[], filters?:[]}` → `{metric, unit, before:{since, until,
  value}, after:{...}, change, change_pct, adds_up, dimensions:[{by, groups, rows:[{value, before, after, change, change_pct}], others?}], summary}` (ADR-0104)
- `POST /metric-definitions/{name}/forecast` `{period?, periods?, filters?}` (analyst) → `{metric, unit, period, history:[[date, value]], forecast:[{since,
  until, value, low, high, current}], total, method, off_by_pct, late, summary}` (ADR-0109)
- `GET /metric-definitions/{name}/goal` (analyst) → `{metric, unit, period, direction, goal, since, until, data_until, so_far, expected, low, high, status,
  summary}`; a definition has `goal: {period, direction, value} | null` (ADR-0111)
- `GET /metric-definitions/review?period=day|week|month|quarter` (analyst) → `{period, since, until, before, metrics:[{metric, unit, value, before, change_pct, usual, unusual} |
  {metric, unit, error}], without_time:[], left_out, summary}` (ADR-0108)
- `GET /metric-definitions/{name}/versions`, `POST .../versions/{id}/restore`, `GET /metric-definitions/deleted` (engineer)
- `GET /catalog/tables/{ns}/{table}/search?q=&limit=` (analyst) → `{table, key, columns, rows}`, best match first; 409 when the table was not made searchable (ADR-0099)
- `POST /assistant/ai-columns/preview` (engineer) `{params, environment}` → `{fields, rows:[{key, input, output}], writes:false}`: three rows, as pipeline `ai_columns` would (ADR-0098)
- `POST /assistant/metrics` (engineer) `{table}` → `{metrics:[MetricIn], rejected:[{name, reason}], model, provider, writes:false}`: drafts from metadata
- `GET /metric-alerts`: the caller's own; `POST` (analyst, signed in) `{metric, measure?:value|change_pct|unusual, period?, op:above|below, threshold, filters?, cron?,
  timezone?}` → `MetricAlert` (201) with `{state:ok|alert|no_data|error, value, compared, usual:{low, high, periods}|null (ADR-0107), why:{by, change, change_pct, rows:[]}|null, checked_at, ...}`; `GET /metric-alerts/active` → `{count}`;
  `POST /metric-alerts/{id}/check`; `PATCH /metric-alerts/{id}` `{enabled?, tell?}`; `DELETE` → 204 (ADR-0097)
- `GET /notify-targets` (admin, signed in) → `[{id, name, kind:webhook|slack|ntfy|email, shown, events:[run_failed|alert|answer], enabled, last_sent_at, last_error, ...}]`, never the address; `POST` `{name, kind, events, url?, secret?,
  email?:{host, port, security:starttls|tls, username?, sender, to:[]}}` → 201; `POST /{id}/test` → `{ok, error}`; `PATCH /{id}` `{enabled}`; `DELETE` → 204; `GET /notify-targets/for-alerts` (analyst) and `/for-answers` → names (ADR-0202);
  `PATCH /assistant/tasks/{id}` `{enabled?, tell?}`
- `GET /catalog/tables/{ns}/{table}/maintenance?limit=20` (viewer+) → `{table, snapshot_count, oldest_snapshot_ms, data_files,
  delete_files, total_size_bytes, avg_file_size_bytes, records, refs:[{name, snapshot_id, type:"branch"|"tag"}],
  metadata_log_entries, last_maintenance:History|null, history:[History], orphan_min_age_s, pipeline:"table_maintenance",
  can_run}` with `History = {operation, dry_run, status:"succeeded"|"failed", run_id, at, detail:{...}}` (ADR-0021).
  `last_maintenance` is the newest succeeded non-dry operation.
- `GET /catalog/tables/{ns}/{table}/access` → `{enforced_by:"polaris", grants:[{role, privileges:[...]}], note}`
- `GET /catalog/search?q=` → `[{kind:"table"|"column"|"namespace", namespace, table?, column?, type?}]`

## SQL
- `GET /sql/engines` (analyst+) → `[Engine]`, `Engine = {name:"duckdb"|"trino", available, default, dialect, catalogs:["lakehouse"],
  writes:bool (this user may write), description}`; trino adds `configured` (full profile), `version`, `error`.
  DuckDB is always available; Trino when `OLH_TRINO_URL` is configured and the coordinator answers (ADR-0018).
- `POST /sql/execute` `{sql, engine?:"duckdb"|"trino", limit?:1000, query_id?}` → `ResultSet & {query_id, engine, elapsed_ms, truncated, statement_type}`
  - `ResultSet = {columns:[{name, type}], rows:[[...]], row_count}` — same shape for both engines (column types are each
    engine's type names).
  - Tables are addressed as `lakehouse.<namespace>.<table>` in both engines; time travel: DuckDB
    `... AT (VERSION => <snapshot_id>)`, Trino `... FOR VERSION AS OF <snapshot_id>`.
  - `engine:"trino"` when Trino is not configured → 400. Guard (both engines): one statement; reads for analysts;
    writes (CREATE TABLE [AS], INSERT, UPDATE, DELETE, MERGE, DROP, ALTER TABLE, CREATE/DROP SCHEMA) only for
    engineer+ and only into `lakehouse.*`; session/transaction/procedure statements, other catalogs (`system`),
    table functions and explicit table locations → 403. Trino: `statement_type` ∈ select|describe|show|explain|create|
    insert|update|delete|merge|drop|alter; engineers' `lakehouse.` references run on the writer catalog
    `lakehouse_rw` (may also be named explicitly); analysts naming `lakehouse_rw` → 403. Catalog/storage denials
    (Polaris) → 403; cancellation or timeout → 408.
- `POST /sql/{query_id}/cancel` → `{cancelled:bool}` (owner or admin; works for both engines; Trino queries are
  cancelled on the coordinator)
- `GET /sql/history?limit=50` → `[QueryHistory = {id, sql, status:"running"|"succeeded"|"failed"|"cancelled", engine, elapsed_ms, row_count, error, username, started_at}]`
- `GET /sql/saved` → `[{id, name, sql, description, created_by, created_at, updated_at, question, checked_by, checked_at}]`; `POST /sql/saved` `{name, sql, description?}`;
  `PATCH /sql/saved/{id}` `{name?, sql?, description?}` (owner or admin); `DELETE /sql/saved/{id}`
- `PUT /sql/saved/{id}/question` `{question}` and `DELETE /sql/saved/{id}/question` (engineer+): confirm or stop that the query answers a question
  (ADR-0113). 422 says why a query cannot be confirmed. New SQL clears it. `GET /sql/saved/broken` (engineer+)
  lists `{id, question, error}` of those that the engine cannot plan any more. Agent turns have `checked: [{id, name, question, checked_by}]`
- `POST /sql/export` `{sql, format:"csv"|"parquet"}` → file download (Content-Disposition) — runs on DuckDB
- `GET /sql/schema` → `{catalog:"lakehouse", tables:[{namespace, table, columns:[{name, type}]}]}` (for autocomplete)

## Pipelines
- `GET /pipelines` → `[{name, title, description, domain, steps:[{name, description, inputs:[...], outputs:[...]}], params:[{name, type, default, description}], last_run:Run|null}]`
- Domain pipelines (M5, ADR-0023) use the same routes. `numerai_medallion` and `train_tabular`/`batch_inference` run as usual. `numerai_submit` is always refused: `POST /pipelines/numerai_submit/runs` (engineer+) returns 202 and the run fails with "Numerai submissions are disabled ...; nothing was sent" (or "no Numerai upload client ..." when `OLH_NUMERAI_SUBMISSIONS_ENABLED` is on); a malformed `model_name` returns 422 before queueing.
- `POST /pipelines/{name}/runs` `{params?:{}, max_retries?:0..10, retry_delay_s?:0..3600}` (engineer+) → `Run` (202)
- `GET /pipelines/runs?pipeline=&limit=50` → `[Run]`
- `GET /pipelines/runs/{id}` → `Run`
- `GET /pipelines/runs/{id}/logs?after=0` → `[{seq, at, level, step, message}]`
- `POST /pipelines/runs/{id}/retry` (engineer+) → new `Run` with the same params, `retry_of` set (409 if queued/running)
- `POST /pipelines/runs/{id}/cancel` (engineer+) → `Run` — queued runs only (e.g. a pending retry); 409 otherwise
- `Run = {id, pipeline, status:"queued"|"running"|"succeeded"|"failed"|"cancelled", params, triggered_by, created_at, started_at, finished_at, error, trigger:"manual"|"schedule"|"retry"|"backfill", attempt, max_retries, retry_of, not_before, schedule_id, backfill_id, backfill_index, executor:"inprocess"|"dagster"|null, external_run_id, external_url, steps:[{name, status, started_at, finished_at, rows_in, rows_out, snapshot_id, message}]}`
- Execution backend (ADR-0017): with `OLH_EXECUTOR=dagster` (full profile) a run stays `queued` until the
  Dagster job claims it; `external_run_id` is the Dagster run id (set at launch) and `external_url` links to
  the Dagster UI (`OLH_DAGSTER_PUBLIC_URL`). Run logs include `Launched as Dagster run <id>`. Statuses, steps,
  logs, retries and cancellation are the same in both profiles; cancelling a launched run also terminates it in Dagster.
- Automatic retries: a failed run with `attempt <= max_retries` queues attempt+1 with `not_before = now + retry_delay_s * 2^(attempt-1)` (capped at 1 h).

### Built-in pipeline `table_maintenance` (ADR-0021)
`POST /pipelines/table_maintenance/runs` (engineer+, like every run) with params `tables` (`<ns>.<table>`, wildcards
`* ? [..]`), `operations` (comma list of `rewrite_data_files`, `expire_snapshots`, `remove_orphan_files`; default all, run in
that order), `dry_run` (default **true**), `retain_last` (5, ≥ 1), `older_than_hours` (120), `orphan_older_than_hours`
(72; below the server floor, 1 h outside test deployments → 422), `target_file_size_mb` (128), `min_input_files` (5),
`compaction_engine` (`auto`|`pyiceberg`|`spark`; `spark` without Spark Connect → run fails). Invalid params → 422 at
submit. Each table/operation is recorded in the table's maintenance history; the run fails if any operation failed.

## Schedules and backfills (lite scheduler, ADR-0015)
- `GET /schedules` → `[Schedule]`; `GET /schedules/{id}`; `GET /schedules/{id}/runs?limit=50` → `[Run]`
- `POST /schedules` `{name, pipeline, cron, timezone?:"UTC", params?:{}, enabled?:true, max_retries?:0, retry_delay_s?:60}` (engineer+) → `Schedule` (201; 409 duplicate name; 422 bad cron/time zone/params)
- `PATCH /schedules/{id}` any of `{cron, timezone, params, enabled, max_retries, retry_delay_s}` (engineer+)
- `DELETE /schedules/{id}` (engineer+) → 204
- `POST /schedules/{id}/trigger` (engineer+) → `Run` (409 if a run of this schedule is queued/running)
- `Schedule = {id, name, pipeline, cron, timezone, params, enabled, max_retries, retry_delay_s, next_run_at|null (null when disabled), last_run_id, last_run_status, last_fired_at, skipped_count, created_by, created_at}`
- Cron: 5 fields, `*`, ranges, lists, steps, `jan`/`mon` names, `@hourly|@daily|@weekly|@monthly|@yearly`; Vixie day-of-month OR day-of-week.
- `POST /backfills` `{pipeline, start, end, unit:"day"|"week"|"month", size?:1, start_param?:"start_date", end_param?:"end_date", params?:{}, max_retries?:0, retry_delay_s?:60}` (engineer+) → `Backfill` (202; ≤1000 windows)
- `GET /backfills?limit=50` → `[Backfill]`; `GET /backfills/{id}` → `Backfill` with `runs`
- `POST /backfills/{id}/cancel` (engineer+) → stops new windows, cancels queued runs
- `Backfill = {id, pipeline, status:"running"|"succeeded"|"failed"|"cancelled", start_param, end_param, windows:[[start,end]], params, max_retries, completed, total, error, created_by, created_at, finished_at, runs:[Run]}`
- `GET /orchestration/status` → `{executor:"inprocess"|"dagster", dagster:{configured, reachable, version, url, error}, lineage_export:{configured, endpoint, marquez:{configured, reachable, url, error}}, last_reconcile_error, scheduler_alive, last_tick, last_error, active_runs, runs_by_status, schedules_enabled, backfills_running}`
  (`executor` was the free-text `"lite (in-process)"` before ADR-0017; `active_runs` lists in-process runs, or runs being launched on Dagster)

## Connections and landing files (ingestion connectors, ADR-0016)
- `GET /connections` → `[Connection]`; `GET /connections/{id}` → `Connection` (viewer+)
- `POST /connections` `{name, kind:"postgres"|"mysql"|"http"|"s3", description?, config, secret?}` (engineer+) → `Connection` (201; 409 duplicate name; 422 invalid config, credentials in config/URL, or missing secret)
- `PATCH /connections/{id}` any of `{description, config, secret, clear_secret}` (engineer+); kind and name are immutable
- `DELETE /connections/{id}` (engineer+) → 204 (409 while a schedule's params reference it)
- `POST /connections/{id}/test` (engineer+) → `{ok, message, elapsed_ms}` — real connectivity check; message redacted
- `Connection = {id, name, kind, description, config, has_secret, created_by, created_at, updated_at}`. The secret is write-only and never returned, logged or audited.
- `config` per kind: postgres/mysql `{host, port?, database, username, sslmode?}` (secret = password);
  http `{base_url, headers?, auth?:{type:"none"|"bearer"|"api_key"|"basic", name?, location?:"header"|"query", username?}, test_path?}` (secret = token/key/password; credential-like header names are rejected);
  s3 `{bucket, access_key_id, endpoint_url?, region?, path_style?}` (secret = secret access key).
- `POST /files/landing` multipart `file` + optional form `folder` (engineer+) → `{path:"landing/<folder>/<name>", size}` (201; 413 over `OLH_LANDING_MAX_BYTES`, default 200 MiB; 422 bad name/extension — csv, json, jsonl, ndjson, parquet)
- `GET /files/landing?folder=` (engineer+) → `[{path, size, modified}]`
- Connector pipelines (run like any pipeline via `POST /pipelines/{name}/runs`; params validated at submission, 422 on error; targets must be `brz_*`; modes `append|replace|merge` with `merge_keys`):
  - `ingest_sql` `{connection, table | query, target_namespace, target_table, mode?, merge_keys?, incremental_column?, chunk_size?}` — watermark in table property `olh.watermark.<column>`
  - `ingest_changes` `{connection, table, publication?, target_namespace, target_table, stop?, chunk_size?}` — PostgreSQL only; keeps the table equal to the source (ADR-0200); slot in table property `olh.changes.slot`
  - `ingest_rest` `{connection | base_url, path, query_params?(JSON), records?(JSONPath), paginator?:"auto"|"none"|"page_number"|"offset"|"cursor"|"link_header"|"json_link", paginator_options?(JSON), max_pages?, target_namespace, target_table, mode?, merge_keys?}`
  - `ingest_file` `{source:"landing/<path>"|"s3://bucket/key"|"http(s)://...", connection?, format?:"auto"|"csv"|"json"|"jsonl"|"parquet"|"document", csv_delimiter?, searchable?, target_namespace, target_table, mode?, merge_keys?}` — `*` allowed in the last path segment
  - Bronze rows carry `_source` (credential-free URI), `_batch_id` (run id), `_ingested_at`; schema drift is a warn-only quality result.

## Notebooks (marimo, ADR-0019)
Notebooks belong to projects: `{project}` is a project name (URL-encoded) or id; `{name}` matches
`[A-Za-z0-9][A-Za-z0-9_-]{0,63}` (stored as `<project dir>/<name>.py` on the notebooks volume).
`NotebookFile = {project, project_dir, name, file, size, modified}` (`modified`: Unix seconds).
- `GET /notebooks/{project}` (viewer+) → `[NotebookFile]`
- `POST /notebooks/{project}` `{name, template?: "gold-features"|"train-and-compare"|"blank", source?}` (engineer+) → 201 `NotebookFile`;
  409 if it exists, 422 for invalid names/unknown templates
- `GET /notebooks/{project}/{name}` (viewer+) → `NotebookFile & {source}`
- `PUT /notebooks/{project}/{name}` `{source}` (engineer+) → `NotebookFile`; `POST .../rename` `{to}` (engineer+);
  `DELETE /notebooks/{project}/{name}` (engineer+) → 204
- `GET /notebooks/{project}/{name}/versions`, `POST .../versions/{vid}/restore` → `NotebookFile`, `GET /projects/{p}/deleted-notebooks`
  (engineer+): as for SQL models (ADR-0084, ADR-0088), with `content: {source}` and also `action:"edit"` for an editor session
- `POST /notebooks/{project}/{name}/run` `{timeout_s?: 5..3600}` (viewer+, interactive login token only) → runs the
  stored notebook headlessly in the notebook container **as the caller** →
  `{project, name, user, ok, error, traceback, outputs:[{type, kind?:"dataframe"|"chart", mimetype, data, rows?, columns?}],
  values:{<variable>: scalar | {kind:"dataframe", rows, columns}}, elapsed_ms, log, exit_code}`; HTTP 200 also when
  the notebook failed (`ok:false`); 429 when `OLH_NOTEBOOK_MAX_RUNS` runs are in progress.
- `POST /notebooks/{project}/{name}/session` (engineer+, interactive login token only) → sets the `olh_nb` cookie
  (HttpOnly, SameSite=Strict, Path=/notebooks, notebook token) and returns
  `{project, name, path:"/notebooks/?file=<dir>/<name>.py", url (OLH_NOTEBOOKS_PUBLIC_URL based, else null), port, expires_in}`.
  Open `url`, or `<scheme>://<host>:<port><path>` (the notebook origin served by the web container).
- `DELETE /notebook-server/session` (no auth) → 204, clears the cookie (called on sign-out)
- `GET /notebook-server/status` (viewer+) → `{configured, reachable, error, public_url, public_port, can_edit}`
- `GET /notebook-templates` (viewer+) → `[{name, title, description}]`
- `GET /notebook-server/auth` (internal; nginx `auth_request`) → 204 + `X-OLH-User` when the `olh_nb` cookie holds a
  valid notebook token of an active engineer+ user, 401 otherwise (403 for lower roles)

Notebook tokens (`typ: "nb"` JWTs used by notebook code) are accepted as bearer tokens by every route but act with
at most the `engineer` role (admin routes → 403), are refused by `.../session` and `.../run`, and `GET /auth/me`
reports the capped role. SDK: `openlakehouse_sdk.notebook.connect()` inside notebooks; `Client.notebooks()`,
`create_notebook()`, `notebook()`, `save_notebook()`, `delete_notebook()`, `run_notebook()`, `read_table()` (Arrow,
via `/sql/export`), `whoami()`, `sql(..., engine=)`.

## Dashboards (ADR-0020)
Roles: viewer+ read; analyst+ create, edit/delete their own, refresh any; engineer+ edit/delete any.
- `GET /dashboards?project=` → `[Summary = {id, name, project, description, template, widget_count, created_by, created_at,
  updated_at, last_refreshed_at, refresh_cron, can_edit}]`
- `POST /dashboards` (analyst+) `{name, project?, description?, layout?, parameters?:[Param], cache_ttl_s?:0..604800,
  refresh_cron?, refresh_timezone?:"UTC", widgets?:[WidgetIn]}` → `Dashboard` (201). 422 for invalid widgets (e.g. not a
  single SELECT, undeclared `$param`), bad cron/timezone.
- `GET /dashboards/{id}` → `Dashboard = Summary & {layout, parameters, cache_ttl_s, refresh_timezone, next_refresh_at,
  last_refresh_error, widgets:[Widget]}`; `PATCH /dashboards/{id}` (same fields, all optional); `DELETE` → 204
- `POST /dashboards/{id}/widgets` `WidgetIn` → `Widget` (201); `PATCH /dashboards/{id}/widgets/{wid}`; `DELETE` → 204
  - `WidgetIn = {title, sql? | saved_query_id? | metric?:{name, by?, grain?, since?, until?, filters?}, engine:"duckdb"|"trino", chart:ChartSpec, position:{x:0..11, y, w:1..12, h:1..12}}`
  - `ChartSpec = {type:"table"|"bar"|"line"|"area"|"scatter"|"map"|"kpi", x?, y:[field ≤ 8], series?, aggregation:"none"|"sum"|"avg"|
    "min"|"max"|"count", stacked, places?:"countries"|"us_states"|"us_counties"|"points"}`; `Widget = WidgetIn & {id, saved_query_name, updated_at}`
  - `Param = {name:[a-z][a-z0-9_]{0,31}, type:"string"|"number"|"integer"|"date"|"boolean", label?, default?, options?}`;
    widget SQL references parameters as `$name`; values are bound by the engine (prepared statement), never spliced.
- `GET /dashboards/{id}/versions` (those who may edit it) → `[{id, action:"update"|"delete"|"restore", changed_by, changed_at,
  changes:[string], written_by, written_at, content}]`: what it was before each change, latest first, at most 50 (ADR-0084).
  `POST /dashboards/{id}/versions/{vid}/restore` → `Dashboard`, also for a deleted one; 409 if it already is that version.
  `GET /deleted-dashboards` → `[{id, name, version_id, deleted_by, deleted_at}]`. The same for SQL models (engineer+):
  `/projects/{p}/models/{name}/versions[/{vid}/restore]` and `/projects/{p}/deleted-models`.
- `GET /projects/{p}/files` (analyst+) → `{project, state, files:{path: text}}`, and `/projects/{p}/files.zip` with the same files
  (ADR-0087). `POST /projects/{p}/files` (engineer+) `{files, dry_run:true, expected_state?}` → `{project, applied, state,
  changes:[{kind:"model"|"dashboard"|"notebook", name, action:"create"|"update"|"unchanged"|"only_here", changes:[string]}], ignored:[path]}`.
  All or nothing is saved and nothing is deleted; 409 if the project is no longer in `expected_state`; 503 if the notebook server
  does not answer.
- `GET /dashboards/{id}/results?params=<JSON object>` (viewer+) → `{dashboard_id, params, last_refreshed_at,
  results:{<widget id>: Result}}` — cached results only, never runs SQL.
- `POST /dashboards/{id}/refresh` (analyst+; viewers 403) `{params?:{}, force?:true, widget_ids?:[...]}` → same shape.
  Runs the widgets with the caller's role and the SQL guard; `force:false` reuses unexpired cached results.
  Unknown params / uncoercible values → 422. Audited as `dashboard.refresh` (`denied` when a widget was rejected).
  - `Result = {widget_id, status:"ok"|"error"|"rejected", columns, rows (≤ 5000), row_count, truncated, error,
    elapsed_ms, refreshed_at, refreshed_by, refreshed_role, cached, expires_at}`
- `GET /dashboard-templates` → `[{name, title, description, widgets, pipeline, needs:[pipeline]}]`; `POST /dashboard-templates/{name}` (analyst+)
  `{name?, project?}` → `Dashboard` (201). Template `markets-overview`; nothing is created automatically.

## Machine learning (MLflow, ADR-0022)
Training and scoring are pipeline runs (`POST /pipelines/{name}/runs`, engineer+):
- `train_tabular` params: `feature_table` (`<ns>.<table>`, default `gld_markets.fct_daily_features`), `target`
  (`target_ret_fwd_5d`), `task` (`auto`: a boolean target gives probabilities; `classification`, `regression`), `where`
  (rows to use, such as `program = '7a' and is_paid_out = true`; compare columns with values, and/or/not/in/is null),
  `features` (comma list, text columns too; empty = numeric non-label columns; `target_`/`label_`/`y_` columns are
  never features), `time_column` (`trade_date`), `entity_column` (`symbol`), `model_family`
  (`sklearn-linear`|`random-forest`|`lightgbm`|`xgboost`|`catboost`|`pytorch-mlp`|`tabicl`, or `best`: all are compared, and the message has `model_family` and `compared`), `hyperparams` (JSON object, keys allow-listed per
  family), `test_fraction` (0.2), `embargo` (5 periods), `seed` (42), `snapshot_id` (train on that Iceberg snapshot),
  `model_name` (`^[a-z][a-z0-9_]{0,47}$`), `experiment` (default = model name), `register` (true: new version +
  alias `challenger`, snapshot tag `ml_<model>_v<version>`). The step message is JSON
  `{mlflow_run_id, model_name, model_version, feature_table, feature_snapshot_id, test_ic_mean, test_rmse}`; for a yes/no
  target `test_auc, test_avg_precision, test_base_rate, test_top10_capture` instead of the last two, with `main_columns`
  (`{column: share}`) and, if one column gives the answer away, `gives_answer_away` (ADR-0173).
- `check_model` params: `model_name`, `alias` (`champion`) or `version`, `where` (default: the filter of the training).
  Appends to `gld_ml.model_checks` and `gld_ml.model_check_columns`; step message `{model_name, model_version, status,
  advice, new_rows, rows_with_answer, measure, error_when_tested, error_now, lead_when_tested, lead_now, columns_moved,
  ...}`. `status`: `fine`, `worse`, `inputs moved`, `challenger better`, `no answers yet` or `no new rows` (ADR-0179).
- `batch_inference` params: `model_name`, `alias` (`champion`) or `version`, `feature_table` (default: the one the
  model was trained on), `snapshot_id`, `since` (date), `where`, `output_table` (default `gld_ml.predictions_<model>`).
  Appends `{<entity>, <time>, prediction, model_name, model_version, model_alias, model_run_id, feature_table,
  feature_snapshot_id, scored_at, olh_run_id}`; step message `{model_name, model_version, table, rows}`.

Routes (MLflow not configured → 503; MLflow errors: not found → 404, invalid → 422, other → 502):
- `GET /ml/status` (viewer+) → `{configured, reachable, version, error, ui_path:"/mlflow/", public_url, public_port, can_promote}`
- `GET /ml/experiments` (viewer+) → `[{experiment_id, name, artifact_location, created_at, updated_at, tags}]` (active only)
- `GET /ml/experiments/{id}/runs?limit=100` (viewer+) → `[RunSummary]`
- `GET /ml/runs/{run_id}` (viewer+) → `RunSummary` with all metrics and params
  - `RunSummary = {run_id, run_name, experiment_id, status, start_time, end_time, metrics, params, tags (olh.* and
    mlflow.source.git.commit), datasets:[{name, digest, source_type:"iceberg", source (JSON: uri, catalog, table,
    snapshot_id), context:"training"|"evaluation"}]}` (list views carry the key metrics/params only)
- `GET /ml/runs/compare?ids=<id>,<id>[,...]` (viewer+, 1–10 run ids) → `{runs:[RunSummary], metrics, params, differing_params}`
- `GET /ml/models` / `GET /ml/models/{name}` (viewer+) → `{name, description, created_at, updated_at, aliases:{alias:
  version}, tags, versions:[{version, aliases, status, run_id, experiment_id, created_at, description, tags, metrics,
  params}]}` (newest version first)
- `POST /ml/models/{name}/promote` `{version, alias?:"champion", reason?}` (engineer+, interactive login token only;
  notebook tokens → 403) → `{name, alias, version, previous_version}`; version not READY → 409; audited `ml.promote`
  (`champion: v<prev|-> -> v<n>`), version tag `olh.promoted_to_<alias>_by`.
- `GET /ml/models/{name}/inputs?version=` (analyst+) → `{model, version, promoted, predicts, learned_from, how_good,
  last_check, yes_no, inputs:[{name, kind:"number"|"text"|"yes_no", values? (text), low?, typical?, high? (number)}]}`
- `POST /ml/models/{name}/ask` `{case:{<input>: value}, version?}` (analyst+, ADR-0180) → `{model, version, promoted,
  predicts, yes_no, answer, usual, low, high, effects:[{input, value, change}], not_given, how_good, notes, summary}`.
  What is not given is averaged over real rows, read as the caller. Unknown inputs or texts → 422; audited `ml.ask`.
- `POST /ml/ui-session` (viewer+, interactive login token only) → sets the `olh_ml` cookie (HttpOnly,
  SameSite=Strict, Path=/mlflow; token type `ml`, refused as a bearer token) → `{path:"/mlflow/", url, port,
  expires_in, can_write}`. Open `url`, or `<scheme>://<host>:<port><path>` (the ML origin served by the web container).
- `DELETE /ml/ui-session` (no auth) → 204, clears the cookie (called on sign-out)
- `GET /ml/mlflow-auth` (internal; nginx `auth_request` with `X-Original-URI`/`X-Original-Method`) → 204 +
  `X-OLH-User`/`X-OLH-Role`; 401 without a valid `olh_ml` cookie of an active user; 403 for writes below engineer and
  for denied endpoints (AI gateway, secrets, assistant, prompt optimisation, prompt lab, UI telemetry); denials audited
  `ml.ui`. Reads = GET/HEAD/OPTIONS and the search POSTs (runs, experiments, datasets, logged models, traces, GraphQL).

SDK: `Client.ml_status()`, `ml_experiments()`, `ml_runs()`, `ml_run()`, `ml_compare()`, `ml_models()`, `ml_model()`,
`ml_promote()`, `train(**params)`, `batch_inference(model_name, **params)`. Notebook template `train-and-compare`.

## Lineage
- `GET /lineage` → `LineageGraph = {nodes:[{id, label, kind:"table"|"source"|"step", layer?}], edges:[{source, target, pipeline, run_id}]}`
- `GET /lineage/openlineage?limit=200` → stored OpenLineage 2-0-2 RunEvents, newest first. Job `{namespace:"openlakehouse", name:"<pipeline>.<step>"}`;
  `run.runId` is a per-step UUID (uuid5 of the pipeline run id and step) with a `parent` facet pointing at the
  pipeline run (`run.runId` = the control-plane run id as a UUID, job `<pipeline>`); datasets in namespace
  `polaris://<catalog>` (sources: namespace `source`). When `OLH_OPENLINEAGE_URL` is set each event is also POSTed
  there (full profile: Marquez `/api/v1/lineage`); export failures appear as WARN run-log lines and never fail a run.

## Backups (ADR-0024)
- Backups are the `platform_backup` pipeline: `POST /pipelines/platform_backup/runs {params: {}}` (or a schedule with
  that pipeline name). It is a recorded run with step logs.
- `GET /backups` (admin) → the archive list, one entry per archive with its name and run id.
- `GET /backups/{name}` (admin) → the encrypted archive bytes (`application/octet-stream`). Invalid or unknown names
  return 404. Downloads are audited as `backup.download`.

## Admin
- `GET /users` / `POST /users {username, password, role, display_name?}` / `PATCH /users/{id} {role?, disabled?, password?}` (admin)
- `GET /audit?limit=100` (admin) → `[{id, at, username, action, resource, outcome:"allowed"|"denied"|"error", detail}]`
- 2026-10-11 Pinned: dlt[sql-database] 1.31.0 (extraction only), PyMySQL 1.2.3 (ADR-0016).

## MCP (ADR-0025)
| Method | Path | Role | Notes |
|---|---|---|---|
| POST | `/mcp` | bearer token (tool-level minimum role) | MCP Streamable HTTP, JSON responses; `initialize`, `ping`, `tools/list`, `tools/call`; notifications → 202. Read-only tools only; see docs/mcp.md |
| GET, DELETE | `/mcp` | — | 405 (no server-initiated stream, stateless) |
