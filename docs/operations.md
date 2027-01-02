# Operator guide (lite and full profiles)

## Install / start / stop
```bash
./olh init      # once: generate .env (random secrets). Keep a secure copy of .env.
./olh up        # build + start + wait for health (idempotent; also used after upgrades)
./olh status
./olh down      # stop, keep data
```
Settings live in `.env`: ports (`OLH_*_PORT`), bind address (`OLH_BIND`, default 127.0.0.1),
limits (`OLH_MAX_CONCURRENT_RUNS`, `OLH_QUERY_TIMEOUT_S`, `OLH_MAX_RESULT_ROWS`), Polaris heap
(`OLH_POLARIS_HEAP`), connector limits (`OLH_LANDING_MAX_BYTES`, default 200 MiB — keep it at or
below the web proxy's `client_max_body_size`; `OLH_CONNECTOR_MAX_DOWNLOAD_BYTES`, default 1 GiB). Behind a TLS-intercepting proxy set `OLH_BUILD_CA_BUNDLE` for image builds.

## Profiles
`lite` (default) runs pipelines on the API's thread pool. `full` adds Dagster (code server,
webserver, daemon) as the pipeline executor and Marquez (API + web) as the OpenLineage backend
(ADR-0017). Both profiles use the same API, UI, schedules, retries and backfills.
```bash
./olh init --profile full   # new .env with OLH_PROFILE=full
./olh up --profile full     # or: start full on an existing .env (the choice is saved to .env)
./olh down && ./olh up --profile lite   # back to lite (`down` stops every profile's containers)
./olh status                # shows the active profile and every container of the project
```
The full profile sets for the api service: `OLH_EXECUTOR=dagster`, `OLH_DAGSTER_URL`
(`http://dagster-webserver:3000`), `OLH_DAGSTER_PUBLIC_URL`, `OLH_OPENLINEAGE_URL`
(`http://marquez:5000/api/v1/lineage`), `OLH_MARQUEZ_URL`, `OLH_MARQUEZ_PUBLIC_URL`. Any of them can be
overridden in `.env` (e.g. to export OpenLineage to another backend). UIs: Dagster on
`OLH_DAGSTER_PORT` (3000), Marquez on `OLH_MARQUEZ_WEB_PORT` (3001), Marquez API on `OLH_MARQUEZ_PORT`
(5000), all bound to `OLH_BIND`. Neither Dagster nor Marquez has authentication: never expose them
beyond the host without a reverse proxy that authenticates (workspace SSO, ADR-0032, covers the workspace only).

Engines (full profile, ADR-0018). `./olh up --profile full` appends `OLH_TRINO_RO_PASSWORD`,
`OLH_TRINO_RW_PASSWORD` and `OLH_SPARK_CONNECT_TOKEN` to `.env` when missing and sets
`OLH_TRINO_URL=https://trino:8443` and `OLH_SPARK_CONNECT_URL=sc://spark:15002` for the API. The API
renders the engines' Polaris credentials, Trino's password file and its self-signed certificate into
the `trino-secrets` / `spark-secrets` volumes at start; Trino and Spark wait for them.
- Trino: HTTPS on `OLH_TRINO_PORT` (8443, bound to `OLH_BIND`), users `olh_ro` / `olh_rw` with the
  passwords from `.env`. The certificate is self-signed: get it with
  `docker compose cp trino:/etc/trino/olh-secrets/tls-cert.pem .` and pass it to your client
  (`trino --server https://127.0.0.1:8443 --truststore-path ...` or the Python client's `verify=`).
  Heap 2 GiB (`infra/compose/trino/jvm.config`), `query.max-memory` 1 GB. `DROP TABLE` through
  Trino fails while Polaris' `drop-with-purge` is disabled; drop through DuckDB or Spark.
- Spark: the Connect server is reachable on the platform network only and requires the token
  (`Authorization: Bearer`). Batch jobs: `./olh spark-submit /opt/olh/jobs/engine_check.py` runs a
  one-off container with the same catalogs (`lakehouse` read-only, `lakehouse_rw` writer). Driver
  memory `OLH_SPARK_DRIVER_MEMORY` (default 1g).
- Rotation: `openlakehouse-api rotate-catalog-credentials` also rotates the engine principals; restart
  `trino` and `spark` afterwards. Changing the Trino passwords in `.env` needs `./olh up --profile full`
  (API re-renders `password.db`, refreshed by Trino within a minute).

Memory, measured with `docker stats` (20 s samples) during
`OLH_ACC_PROFILE=full scripts/acceptance.sh` (e2e suite incl. the engine tests, synthetic data) on a
4 vCPU / 16 GB sandbox, peak per container (2026-10-11, with Trino and Spark):

| Container | Peak RSS | Profile |
|---|---|---|
| polaris | 406 MiB | lite |
| rustfs | 337 MiB | lite |
| api | 294 MiB | lite |
| postgres | 131 MiB | lite |
| web | 9 MiB | lite |
| trino (heap cap 2 GiB) | 1072 MiB | full |
| spark (Connect server, driver 1 GiB) | 781 MiB | full |
| spark-submit job container (one-off) | 494 MiB | full |
| dagster-code (incl. run workers) | 790 MiB | full |
| marquez | 359 MiB | full |
| dagster-daemon | 218 MiB | full |
| dagster-webserver | 155 MiB | full |
| marquez-web | 28 MiB | full |

The whole full stack peaked at ~4.3 GiB of container memory at one time (sum per sample: 4436 MiB);
the lite components account for ~1.2 GiB of that. Trino can grow to its 2 GiB heap plus ~0.5 GiB
off-heap under real queries (`query.max-memory` 1 GB). Real pipelines need more: each Dagster run
worker is a separate Python process that loads the plugins (~300–500 MiB plus the data it
processes), up to `OLH_MAX_CONCURRENT_RUNS` at once. Recommended minimum: **lite 4 GB RAM, full
12 GB RAM** (16 GB comfortable; ADR-0010's 32 GB figure leaves room for notebooks and ML in M3/M4).
Marquez heap: `OLH_MARQUEZ_HEAP` (default 384m).

Backups (`./olh backup`) cover the control-plane and Polaris databases and the warehouse bucket. The
`dagster` and `marquez` databases are not backed up: the control plane is the run of record and keeps
every OpenLineage event (`GET /api/lineage/openlineage`), so Marquez can be re-fed after a restore.
A restored stack starts in the lite profile unless started with `--profile full`.

Switching profiles while runs are queued/running: runs launched on Dagster are reconciled only by an
API with `OLH_EXECUTOR=dagster`; let them finish (or cancel queued ones) before switching to lite.

## Notebooks (ADR-0019)
The lite profile runs a `notebooks` container (marimo 0.25.1 editor + notebook agent). Users open notebooks from
the **Notebooks** page; the editor runs on the notebook origin `http://<OLH_BIND>:<OLH_NOTEBOOK_PORT>/notebooks/`
(default 8082, served by the web container) and requires a notebook session started from the workspace
(engineer+). Everyone can **Run** a saved notebook headlessly as themselves.
- Files: volume `<project>_notebooks-data`, `/notebooks/<project>/<name>.py`, mounted only into `notebooks`.
  Included in `./olh backup` (`notebooks.tar`) and restored by `scripts/restore.sh`.
- Secret: `OLH_NOTEBOOK_SERVER_TOKEN` (generated by `./olh init`, appended by `./olh up` when missing) — shared by
  the web container (injected by nginx) and marimo. Rotate: change it in `.env`, `./olh up`.
- Limits: `OLH_NOTEBOOKS_MEMORY` (2g), `OLH_NOTEBOOKS_CPUS` (2), pids 512; headless runs
  `OLH_NOTEBOOK_MAX_RUNS` (2 concurrent), `OLH_NOTEBOOK_RUN_TIMEOUT_S` (max 600 s; default per run 300 s);
  editor kernels close `OLH_NOTEBOOK_SESSION_TTL_S` (600 s) after the browser disconnects; notebook sessions
  (cookie) last `OLH_NOTEBOOK_TOKEN_TTL_S` (4 h).
- No egress: the container is on an internal network (`<network>-notebooks`) with only `api` and `web`; packages
  cannot be installed from the editor. Add libraries by pinning them in `packages/notebooks/pyproject.toml`
  (`uv lock`) and rebuilding the image.
- Behind a TLS reverse proxy (M6): publish the notebook origin as its own host or port, set
  `OLH_NOTEBOOKS_PUBLIC_URL` (e.g. `https://notebooks.example.org`) and `OLH_NOTEBOOK_COOKIE_SECURE=true`.
- Memory (measured with `docker stats`, 20 s samples, during the lite `scripts/acceptance.sh` of 2026-10-11, which
  opens the editor in the browser and runs notebooks headlessly): notebooks container peak 290 MiB (api 610, polaris 355, rustfs 230, postgres 84, web 12 MiB);
  whole lite stack peak ~1.6 GiB (1572 MiB) of container memory at one time. Each open editor session adds a kernel
  process (~100–200 MiB plus the data it loads).
- Full profile (`OLH_ACC_PROFILE=full scripts/acceptance.sh`, same sampling): notebooks peak 296 MiB; whole stack
  peak ~4.3 GiB (4352 MiB; trino 972, dagster-code 766, spark 684 MiB are the largest).

## Dashboards (ADR-0020)
Dashboards live in the control-plane database (tables `dashboards`, `dashboard_widgets`, `dashboard_results`), so
they are in every `pg_dump` backup and survive restarts. Widgets run with the role of whoever refreshes; viewers see
the cached result of the last refresh. Settings: `OLH_DASHBOARD_CACHE_TTL_S` (3600, per-dashboard `cache_ttl_s`
overrides it), `OLH_DASHBOARD_MAX_ROWS` (5000 rows stored per widget). Scheduled refreshes (`refresh_cron`) run in the
scheduler tick, one dashboard at a time, as the owner; a disabled owner or one demoted below analyst stops them
(`last_refresh_error` says why). The Markets overview template is created only when someone clicks it.

## Undoing changes to SQL models and dashboards (ADR-0084)
Every change keeps the version before it (table `asset_versions`, the latest 50 of each). To go back: Transforms → the model →
History, or a dashboard → Edit → History. Deleted ones are under "Recently deleted" on both pages. Going back can be undone the
same way. A restored model changes its table at the next build. Tables have their own history: Iceberg snapshots. Deleting a
project also removes the versions of its models.

## Projects in Git (ADR-0087)
The SQL models, dashboards and notebooks of a project can be kept as text files, to review them, to have a history elsewhere or to copy them to
another project or installation. In the web app: Transforms → Project files. In a Git checkout, with the Python SDK:

```bash
export OLH_URL=https://lakehouse.example OLH_TOKEN=...   # or OLH_USER and OLH_PASSWORD
python -m openlakehouse_sdk export my-project lake/      # --prune also deletes files of what is gone
git add lake && git commit -m "Update models"
python -m openlakehouse_sdk import my-project lake/      # shows what would change
python -m openlakehouse_sdk import my-project lake/ --apply
```
With the local certificate authority, set `SSL_CERT_FILE` to `.tls/openlakehouse/ca.crt`. An export needs an analyst. An import needs an engineer, never deletes
anything does not build tables and does not run notebooks. What it replaces is in the history of each model, dashboard and notebook. The files contain the SQL and
descriptions, not the data: do not write secrets in them.

## Undoing changes to notebooks (ADR-0088)
Notebooks → History shows what a notebook was before each change and goes back. The editor saves by itself, so everything done in one
editor session is one change: the version kept is what the session opened. Close the notebook in the editor before going back, because
an open editor can save over it. Deleted notebooks are under "Recently deleted" on the same page. The versions are in the control-plane
database, so they are in its backups; the files are in `notebooks.tar`.

## Table maintenance (ADR-0021)
Iceberg tables accumulate snapshots and small files with every commit. Maintenance is the built-in pipeline
`table_maintenance` (Pipelines page, or **Data Explorer → table → Maintenance**). Engineers only; **dry run by
default**; nothing is scheduled automatically.

Runbook:
1. Look first: Data Explorer → Maintenance shows snapshots, data files, average file size and the last run. Start a
   dry run (default) and read the run log / history: what would be expired, rewritten, deleted.
2. Back up if the old snapshots matter (`./olh backup`): **expired snapshots are gone from time travel and from
   every later backup**. Never run with `dry_run=false` while `./olh backup` is copying the bucket.
3. Run for real, one operation at a time for large tables, e.g.
   `{"tables": "gld_markets.*", "operations": "rewrite_data_files,expire_snapshots", "dry_run": false}`.
   Order within a run: compaction → expiry → orphan cleanup, so the files compaction replaced are deleted by expiry
   once no retained snapshot needs them.
4. Orphan cleanup (`remove_orphan_files`) deletes only objects under the table location that no snapshot or metadata
   references **and** that are older than `orphan_older_than_hours` (default 72 h). The server never allows less than
   `OLH_MAINTENANCE_ORPHAN_MIN_AGE_S` (default and minimum 3600 s outside test deployments), so files of writes in
   progress survive. Run it rarely (weekly) and never during a backup or a restore.
5. Compaction: lite profile rewrites each partition with many small files through pyiceberg in one atomic commit
   (memory-bound: partitions over `OLH_MAINTENANCE_COMPACTION_MAX_ROWS`, 20 M rows, are refused — use the full
   profile); full profile calls Spark `rewrite_data_files` (`compaction_engine=auto` picks Spark when
   `OLH_SPARK_CONNECT_URL`/`OLH_SPARK_CONNECT_TOKEN` are set). A concurrent commit to the same table makes the
   compaction commit fail without changing data; re-run it.
6. Failures are per table/operation (history status `failed`, error in `detail`); the run fails if any did. Nothing
   is partially deleted on a refused orphan scan (e.g. the listing does not contain the table's own data files).

Recommended cadence for pipeline-written tables: weekly `rewrite_data_files,expire_snapshots` (retain 5, older than
5 days), monthly `remove_orphan_files`. `scripts/acceptance.sh` deploys with `OLH_ENVIRONMENT=test` and a 10 s orphan
floor so the e2e test can remove a freshly planted file; never set those in production.

## Machine learning (MLflow, ADR-0022)
Both profiles run an `mlflow` container (MLflow 3.19.0 tracking server + model registry). It has no published port
and sits only on the internal network `<network>-ml`, together with api, the Dagster services, web, postgres and
rustfs. Users open it from the **Models** page. The UI is served by the web container on the ML origin
`http://<OLH_BIND>:<OLH_MLFLOW_PORT>/mlflow/` (default 8083) behind platform auth. Viewers and analysts read;
engineers and admins can also change things. The AI gateway, secrets and assistant endpoints are always refused.
- Train: the `train_tabular` pipeline (Pipelines page, SDK `olh.train(...)` or the `train-and-compare` notebook
  template). Each run registers a new version as `@challenger`. Promote on the Models page (engineers; audited
  `ml.promote`). Score: the `batch_inference` pipeline (default `@champion`) appends to `gld_ml.predictions_<model>`;
  schedule it like any pipeline.
- Choice between labels (ADR-0183): when `target` is a text column, the model gives the most likely of its values and the
  chance of each. Up to 20 labels with 20 rows or more are learned, the rest is `(other)`. For a number that is a code, set
  `task=categories`. Batch scoring writes `prediction`, `probability` and `probabilities` (JSON).
- Yes/no questions (ADR-0173): when `target` is a yes/no column, the model gives the probability of yes. Name text columns
  in `features` to use them, and pick rows with `where`. Example on the business loans (`loans_medallion`), a minute:
  `feature_table=gld_loans.fct_loan`, `target=is_charged_off`, `time_column=approved_on`, `entity_column=lender_id`,
  `features=amount_usd,interest_rate_pct,jobs,industry_code,state_code,business_type`, `embargo=366`,
  `where=program = '7a' and is_paid_out = true and approved_on >= '2003-01-01' and approved_on < '2017-01-01'`.
  Recent loans are left out because it is not known yet how they end. A warning names a column that gives the answer
  away; try it by adding `term_months`.
- Storage: the backend store is the Postgres `mlflow` database (created by `db-init`). Artefacts are stored at
  `s3://lakehouse/mlflow/<experiment>/...` and written only by the server (`--serve-artifacts`) as the RustFS user
  `olh-mlflow`. That user's policy is limited to the `mlflow/` prefix; the API creates or updates it at every start.
  Its secret `OLH_MLFLOW_S3_SECRET` is generated by `./olh up`. To rotate it, change it in `.env` and run
  `./olh up` (the API updates the RustFS user before MLflow restarts).
- Backups: `./olh backup` dumps the `mlflow` database. The artefacts are in the warehouse bucket copy. A restored
  stack keeps models, versions, aliases and metrics (checked by `test_03_persistence.py`).
- The training snapshot of each registered version is tagged `ml_<model>_v<version>` on the feature table, so
  `table_maintenance` snapshot expiry keeps it and the version stays reproducible. Remove old tags when you
  archive a model version.
- Settings: `OLH_MLFLOW_MEMORY` (1g), `OLH_MLFLOW_WORKERS` (2 uvicorn workers), `OLH_MLFLOW_TOKEN_TTL_S`
  (UI cookie, 4 h), and `OLH_MLFLOW_ALLOWED_ORIGINS` (extra browser origins for state-changing requests, e.g. when
  publishing the ML origin under another host). Behind a TLS reverse proxy (M6): publish the ML origin as its own
  host or port and set `OLH_MLFLOW_PUBLIC_URL`.
- Training runs inside the API process in lite (a Dagster run worker in full). Each family uses a single thread by
  default (deterministic). Memory grows with the feature table (the snapshot is read into pandas) plus about
  300–400 MiB for the ML libraries.
- Watch models (ADR-0179): schedule `check_model` (`model_name`) after the pipeline that brings new rows. It measures the
  champion on rows newer than all it has seen and writes one row to `gld_ml.model_checks`, with a `status` and what to do.
  The Models page shows the last result. `worse`: train again. `challenger better`: promote the newer version. `inputs
  moved`: the rows look different now, so watch the next checks. If the training filter has an end date, give `where`
  without it.
- Ask a model (ADR-0180): the form on the Models page, the assistant, or `POST /api/ml/models/{name}/ask` with `{"case": {...}}`.
  Each question has the model answer up to 200 rows for each thing that is given, so a slow family such as `tabicl` takes
  seconds. Every question is in the audit log as `ml.ask`.
- `model_family=best` (ADR-0178) tries every family with its standard settings: each learns from the first three quarters
  of the training periods (at most 50,000 rows) and is measured on the last quarter (at most 10,000). The best is then
  trained on all training rows. The run log and the Models page show how each did. It adds 5 to 30 seconds. `tabicl` takes
  part up to 20,000 training rows, if its weights can be fetched. Where they cannot, the log says so and the others go on.
- `tabicl` (ADR-0177) is an open foundation model for tables. It is not trained: it reads up to `context_rows` rows (4,000)
  whenever it answers. Try it for yes/no questions with few rows; with many rows `lightgbm` is better. The first run
  fetches the weights from Hugging Face (110 MB for yes/no, 114 MB for numbers) into `OLH_TABICL_WEIGHTS_DIR` (default
  `/var/lib/openlakehouse/weights`). In a closed network set `OLH_TABICL_WEIGHTS_URL` to a mirror, or put the file that
  the error names into that folder. Every version stores its weights, about 105 MB. A loaded model needs about 0.8 GB
  of memory. Hyperparameters: `context_rows` (50 to 50,000), `n_estimators` (passes over the rows, 1), `num_threads` (4)
  and `device`.
- Families: `sklearn-linear`, `random-forest`, `lightgbm`, `xgboost`, `catboost`, `tabicl` and `pytorch-mlp` (ADR-0040;
  hyperparameters `hidden_layers`, `hidden_units`, `epochs`, `batch_size`, `learning_rate`, `weight_decay`,
  `num_threads`, `device` = `auto`|`cpu`|`cuda`). The images are CPU builds (`xgboost-cpu`, torch `+cpu`).

## GPU training (ADR-0040)
- Needs an NVIDIA driver and the NVIDIA Container Toolkit on the host (`docker info` lists the `nvidia` runtime).
- `./olh gpu enable` rebuilds the api image with CUDA PyTorch (`OLH_TORCH_INDEX`, default
  `https://download.pytorch.org/whl/cu132`; pick the index that matches your driver) and starts the stack with
  `infra/compose/docker-compose.gpu.yml`, which reserves the GPUs for `api` and `dagster-daemon` (`OLH_GPU_COUNT`,
  default all). `./olh gpu status` prints what PyTorch sees; the Models page shows it too.
- `pytorch-mlp` with `device: auto` (default) uses the GPU when one is visible; `device: cpu` forces CPU (bit-identical
  reruns); `device: cuda` fails the run if no GPU is visible. The run records `train_device`.
- `./olh gpu disable` goes back to the CPU image and drops the reservation. Other families stay on CPU.
- Image sizes (2026-10-17): `openlakehouse/mlflow` 1.36 GB. `openlakehouse/api` 2.37 GB, of which about 0.6 GB is
  ML libraries (catboost 268 MB, scipy 139 MB, scikit-learn 48 MB, mlflow-skinny 38 MB, matplotlib 34 MB,
  xgboost 25 MB, lightgbm 10 MB).

## Feature views and training sets (ADR-0033)
- **Features** page (or `/api/features/views`): an engineer registers a feature view over any readable table: entity
  column, event-time column (date or timestamp), numeric feature columns, *available after* (publication delay,
  e.g. `1d`) and *valid for* (optional TTL). Label-like columns (`target_*`, `label_*`, `y_*`) are refused.
- Build a training set from the page or with the `build_training_set` pipeline (`name`, `spine_table`,
  `entity_column`, `time_column`, `labels`, `feature_views`). It writes `gld_ml.training_<name>` with columns
  `<view>__<feature>` and `<view>__as_of`; label columns must be named `target_*`, `label_*` or `y_*`. Train on it
  with `train_tabular` (`feature_table=gld_ml.training_<name>`). Schedule it, or trigger it on table changes, to keep
  it fresh. Coverage per view is in the run's quality checks.
- Each build overwrites the table; earlier builds stay readable by snapshot until `table_maintenance` expires
  them. The table property `olh.training.definition` and the snapshot summary `olh.training.sources` record what
  was joined and at which snapshots.
- `GET /api/features/views/<name>/values?entity=…&as_of=…` (analyst+) returns the values a training set would have
  used at that time; useful for debugging.

## Online feature store (ADR-0258)
- **Features → Put online** (engineer), or the pipeline `publish_features` with `feature_views=<names>`, copies the newest available values of each entity into the control-plane database. Without names it refreshes all views that are online: put that on a schedule, or trigger it when the tables change.
- `POST /api/features/online` (analyst+) with `{"views": ["px", "fund"], "entities": ["AAPL", "MSFT"]}` returns the values as `<view>__<feature>`, like a training set, with their event times and `published_at`. The caller must be able to read the table of each view.
- `POST /api/ml/models/<name>/predict` with `{"lookup": {"entities": ["AAPL"], "online": true}}` answers from it, for a model that was trained on a training set of these views.
- Limits: 200,000 entities for each view, 500 entities and 20 views for each request. A change of the definition takes a view offline until the next `publish_features`. **Take offline** removes only the copy.

## Model serving (ADR-0036)
- `POST /api/ml/models/<name>/predict` (analyst+) with `{"alias": "champion"}` (default) or `{"version": 3}` and either
  `"instances": [{feature: value, …}]` (up to 1000) or `"lookup": {"entities": [...], "as_of": "2026-01-31"}`. A
  lookup reads the newest row per entity at or before `as_of` from the model's training feature table, as the caller.
- Models are loaded into the API process (4 at most, least recently used evicted); an alias change is seen within
  30 s. Calls are audited as `ml.predict`. For heavy or GPU models, keep batch inference.

## Catalog environments (ADR-0034)
- Besides prod (`OLH_CATALOG`), bootstrap creates one Polaris catalog per entry of `OLH_CATALOG_ENVIRONMENTS`
  (default `dev,test`), named `<catalog>_<env>`, with the same grants. Set it to an empty value for prod only;
  removing an environment from the list hides it but does not delete its catalog or data.
- Pick the environment in the top bar (Data Explorer, SQL editor, search) or in the run and schedule forms
  (`"environment": "dev"` in the API). Pipelines need no change: they write to the environment of their run.
  Only DuckDB queries non-prod catalogs; Trino, Spark, notebooks, dashboards and MCP read prod.
- Promote a table from its page in the Data Explorer (Promote) or with `POST /api/catalog/promote`
  `{namespace, table, from_environment, to_environment}`. The current snapshot is copied in one commit; an
  existing target keeps its history and gains new columns. Engineers can promote into dev/test, admins into prod.
  The table property `olh.promoted_from` says where the data came from. Promotion reads the table into the API's
  memory, so keep it for curated tables.

## Per-user catalog principals (ADR-0035)
- Each user or service account that browses or queries the lakehouse gets a Polaris principal `olh_u_<id>` on
  first use. The table Access tab shows which one a caller uses; admins list them at `GET /api/catalog/principals`.
- Lowering a role revokes `olh_writers`; disabling an account deletes its principal. If Polaris is down during
  such a change, the audit log has a `catalog.principal.sync` event with outcome `failed`: repeat the change
  once Polaris is back (sessions are scoped to the current role meanwhile, so nothing is exposed).
- Pipelines, schedules, dashboards, Trino and Spark still use the service principals. Set
  `OLH_CATALOG_USER_PRINCIPALS=false` to use the service principals for everything.

## Restricted schemas (ADR-0086)
An admin restricts a schema under **Settings, Catalogs** (it need not exist yet). Viewers and analysts can then no longer read its
tables with any engine or in any environment; the assistant and connected apps cannot either. The list says when a restriction is not in
force yet, for example because Polaris is restarting; it is tried again every minute. Restrict a schema before loading data into it:
table credentials handed out earlier stay valid for up to an hour.

To let one viewer or analyst read it, type the username next to the schema and choose **Share** (ADR-0110). The person sees it in the Data
Explorer, the SQL editor and metrics, but not in dashboards, notebooks, Trino, Spark or the assistant. The cross next to a name takes
it away again at once. Removing the restriction also ends its shares.

With SCIM provisioning, you can also pick a group under **Share with a group** (ADR-0114). Its members can read the schema as long as they are in the
group: when your identity provider removes somebody, the access ends at once.

To undo it, choose **Remove restriction**. Before downgrading to 1.6.0 or older, move restricted data elsewhere: those versions let
everyone read it again.

## Real exchange rates (ADR-0116)
**Pipelines, Markets: Bronze → Silver → Gold** loads the last year of the European Central Bank's daily rates from `data-api.ecb.europa.eu`. For a daily
schedule, use a time after 16:00 Central European Time on working days, with `days` = 14. Give `start_date` for more history, back to 1999-01-04.
In a closed network, set `OLH_RATES_URL` to a mirror. When you upgrade from a version before 1.18, the first run removes the prices that those versions
made up.

## Load real data (ADR-0128)
A new installation is empty. The card **Real data** on the home page and under **Pipelines** lists all sources. An engineer loads one with **Load**, or everything that is
missing with **Load all**: the runs queue, and `OLH_MAX_CONCURRENT_RUNS` of them run at a time. The installation needs access to the services that the sections of each
source name. **Open dashboard** makes the ready-made dashboard, or opens the one that is there.

**Keep up to date** gives a loaded source a schedule that fits the days on which it publishes (ADR-0129). It loads only recent data, and keeps the choices of the last
run, such as the stations of the weather. Change, pause or delete it under **Schedules**, like any other.

## Countries of the world (ADR-0125)
**Pipelines, Countries: Bronze → Silver → Gold** loads 27 yearly figures of every country since 1960 from `api.worldbank.org`, without a key, in about ten seconds. A new
edition comes out every few weeks, so a weekly schedule is enough: an edition that is loaded already is not stored again. In a closed network, set
`OLH_WORLD_BANK_URL` to a mirror of the interface. Impossible values that were set aside are in `slv_countries.rejects`. To join other data, use the ISO code
`country_code`, or `iso2` for codes of two letters, and leave out rows with `is_group` in sums.

## European economies (ADR-0132)
**Pipelines, European economies: Bronze → Silver → Gold** loads monthly inflation, unemployment, bond yields and industrial production of European countries from
`ec.europa.eu`, without a key, in a few seconds. Every run asks for all months, because Eurostat corrects old ones, and stores a table only when Eurostat updated it. A daily
schedule on working days fits. In a closed network, set `OLH_EUROSTAT_URL` to a mirror of the interface. Values that were set aside are in `slv_europe.rejects`. Leave out rows
with `is_group` in sums. `country_code` is the same as in `gld_countries.dim_country`, which has capitals and coordinates.

## Banks of the United States (ADR-0140)
**Pipelines, US banks: Bronze → Silver → Gold** asks `api.fdic.gov`, without a key. The first run takes about two minutes for the quarters since 2015; set `from_year` for earlier
ones, back to 1984. Later runs ask for new quarters, and for the last five again when the FDIC has a new edition. Figures of a quarter come about seven weeks after it ends, and
the list of banks changes every week, so a schedule once a week fits. In a closed network, set `OLH_FDIC_URL` to a mirror that answers in the same way.
Assets, deposits and equity are of the last day of a quarter: add them up over banks, never over quarters. The dashboard template is **Banks of the United States**.

## Foreign holders of US securities (ADR-0146)
**Pipelines, Foreign holders of US securities: Bronze → Silver → Gold** loads three files of 2 MB in all from `ticdata.treasury.gov`, without a key, in about 20 seconds. The
Treasury publishes a new month around the 18th, six weeks after it ends, and revises older ones; a file that is loaded already is not stored again. In a closed network, set
`OLH_TIC_URL` to a folder with `slt_table1.txt`, `slt_table2.txt` and `slt_table3.txt`. When the Treasury adds a country, its rows are set aside with the reason *unknown country*:
add its code to `countries.py` of the plugin. The dashboard template is **Foreign holders of US securities**.

## US house prices (ADR-0143)
**Pipelines, US house prices: Bronze → Silver → Gold** loads one file of 17 MB from `www.fhfa.gov`, without a key, in about 10 seconds. New months come at the end of each month,
and new quarters two months after their end, so a schedule once a week fits; a file that is loaded already is not stored again. The agency revises old figures with every edition.
In a closed network, set `OLH_FHFA_URL` to a folder with `hpi_master.csv`. The dashboard template is **US house prices**.

## Central banks (ADR-0137)
**Pipelines, Central banks: Bronze → Silver → Gold** loads three files from `data.bis.org`, without a key, in about 10 seconds. The BIS updates them every week or two, so a
schedule once a week fits; a file that is loaded already is not stored again. In a closed network, set `OLH_BIS_URL` to a folder with the three files. Inflation comes weeks after the
rate, so the newest months have a rate and no inflation. When another country takes the euro, add it to `countries.py` of the plugin. Everybody who shows the figures has to name
the Bank for International Settlements.

## Electricity of the world (ADR-0135)
**Pipelines, Electricity of the world: Bronze → Silver → Gold** loads two files from `files.ember-energy.org`, without a key, in a few seconds. Ember updates them twice a month,
so a schedule on two days of the week fits; a file that is loaded already is not stored again. In a closed network, set `OLH_ELECTRICITY_URL` to a folder with both files. Rows
that were set aside are in `slv_electricity.rejects`. Years cover about 210 countries, months about 90, and the newest months are not there for all of them: compare countries
by year, or look at `last_month` in `gld_electricity.dim_country`. Leave out rows with `is_group` in sums. The licence, CC BY 4.0, asks everybody who shows the figures to name
Ember.

## US national debt (ADR-0127)
**Pipelines, US national debt: Bronze → Silver → Gold** loads what the US government owes from `api.fiscaldata.treasury.gov`, without a key, in a few seconds. The first run
loads everything since 1993, later runs the last two years. The debt of a day comes on the next working day, and the kinds of securities in the first days of a month, so a
daily schedule fits. In a closed network, set `OLH_DEBT_URL` to a mirror of the interface. The newest auctions
(ADR-0147) come from `www.treasurydirect.gov`; `OLH_TREASURY_DIRECT_URL` names a mirror of it. Rows that were set aside are in `slv_debt.rejects`. A run that stops with "do not
fit together" means that the Treasury's tables contradict each other: run it again a day later. What the interest really cost is in `gld_debt.fct_interest_month` since May
2010 (ADR-0131). `interest_a_year_usd` in `gld_debt.fct_security_month` is an estimate at the rates of that month.

## Large economies and their forecasts (ADR-0159)
**Pipelines, Large economies and their forecasts: Bronze → Silver → Gold** asks `sdmx.oecd.org` for months, quarters, prices and the newest Economic Outlook, without a key, in under a minute.
`start_year: 1960` gets everything there is. The OECD allows about 60 requests an hour for each address, and a run needs five. In a closed network, set `OLH_ECONOMIES_URL` to a mirror. "The OECD
no longer delivers" names an indicator that is gone: Gold keeps the last good load. The dashboard template is **Large economies and their forecasts**. To start again, delete the tables of
`brz_economies`, `slv_economies` and `gld_economies`.

## Storms and earthquakes (ADR-0161)
**Pipelines, Storms, their damage and earthquakes: Bronze → Silver → Gold** fetches one file of storms a year from `www.ncei.noaa.gov` (340 MB for all years since 1996) and one answer a year from
`earthquake.usgs.gov`, without a key. The first run takes a few minutes and about 1.5 GB of memory. Later runs fetch only the years that NOAA has corrected, and the last two years of earthquakes. To
load less, set `start_year`. In a closed network, set `OLH_STORMS_URL` to a mirror of the folder and `OLH_EARTHQUAKES_URL` to a mirror of the service. "The storms of 2026 are from 3 states only" says
that a file is not complete: Gold keeps the last good load. The dashboard template is **Storms and earthquakes**. To start again, delete the tables of `brz_hazards`, `slv_hazards` and `gld_hazards`.

## US counties (ADR-0162)
**Pipelines, US counties: Bronze → Silver → Gold** fetches four files, 13 MB in all, without a key: two tables from `apps.bea.gov`, the list of people from `www2.census.gov` and the house prices of
counties from `www.fhfa.gov`. A file that is loaded already is not stored again. The agencies publish once a year: people and house prices in March, income and output in December. In a closed network,
set `OLH_BEA_URL`, `OLH_CENSUS_URL` and `OLH_FHFA_COUNTIES_URL` to mirrors of the folders. "The figures of the counties, the states and the country do not fit together" says that a file is not complete:
Gold keeps the last good load. The dashboard template is **US counties**. To start again, delete the tables of `brz_us_counties`, `slv_us_counties` and `gld_us_counties`.

## Emissions of countries (ADR-0163)
**Pipelines, CO2 and greenhouse gases of countries: Bronze → Silver → Gold** fetches one file of 34 MB from `owid-public.owid.io`, without a key. A file that is loaded already is not stored again.
A new year comes in November; methane and what people consume come a year later. In a closed network, set `OLH_EMISSIONS_URL` to a mirror of the folder. "The emissions of the countries, the fuels and
the world do not fit together" says that the file is not complete: Gold keeps the last good load. The dashboard template is **Emissions of countries**. To start again, delete the tables of
`brz_emissions`, `slv_emissions` and `gld_emissions`.

## Stress in financial markets (ADR-0259)
**Pipelines, Stress in financial markets: Bronze → Gold** loads the Financial Stress Index of the US Office of Financial Research, one file without a key, in a few seconds, and by default each weekday at 22:40 UTC. Each run replaces the whole history, because the office corrects old days. "The causes of the index are ... away from it" or "a format that this pipeline does not know" mean that the office changed the index: Gold keeps the last good load. In a closed network, set `OLH_MARKET_STRESS_URL` to a mirror of `fsi.csv`. The dashboard template is **Stress in financial markets**.

## Hedge funds and funding markets (ADR-0158)
**Pipelines, Hedge funds and funding markets: Bronze → Silver → Gold** loads every series from `data.financialresearch.gov`, without a key, in under a minute. Hedge funds are by quarter and come
about ten weeks after its end, repo by trading day, money market funds by month. Repo numbers are preliminary for about a quarter (`is_final`). In a closed network, set `OLH_FUNDING_URL` to a
mirror. "The numbers of the OFR do not add up" means that its series changed: Gold keeps the last good load. The dashboard template is **Hedge funds and funding markets**. To start again, delete
the tables of `brz_funding`, `slv_funding` and `gld_funding`.

## Complaints about banks and lenders (ADR-0156)
**Pipelines, Complaints about banks and lenders: Bronze → Silver → Gold** asks `www.consumerfinance.gov` for the numbers of the last five years, without a key, in some minutes; `years: 15`
gets everything since 2012. A quarter is loaded a month after its end. In a closed network, set `OLH_COMPLAINTS_URL` to a mirror. The dashboard template is **Complaints about banks and
lenders**. To start again, delete the tables of `brz_complaints`, `slv_complaints` and `gld_complaints`.

## US government contracts (ADR-0153)
**Pipelines, US government contracts: Bronze → Silver → Gold** asks `api.usaspending.gov` for the sums of the last 10 fiscal years, without a key, in about eight minutes; the weekly refresh asks for the newest three only. A fiscal year starts in
October of the year before. The armed forces publish 90 days late, so a year is marked `is_complete` from the end of December. `end_year` and `years` choose other years, back to 2008. Amounts
are what was promised in the year, not what was paid; they are below zero where more was cancelled than signed. Companies are there since 2023. In a closed network, set
`OLH_USASPENDING_URL` to a mirror. The dashboard template is **US government contracts**.

## US government budget (ADR-0150)
**Pipelines, US government budget: Bronze → Silver → Gold** loads taxes, customs duties and spending by month since 2015, and the cash by day since 2005, from the same service as the
national debt and with the same setting `OLH_DEBT_URL`. It takes a few seconds. The budget of a month comes out in the middle of the next one, and the cash each working day. For a year, use
`last_12m_usd` of September or `fiscal_year_to_date_usd`: single months do not have later corrections. A run that stops with "do not fit together" means that the lines are not the
Treasury's total: run it again a day later.

## Interest rates (ADR-0123, ADR-0126)
**Pipelines, Interest rates: Bronze → Silver → Gold** loads the US Treasury's daily rates from `home.treasury.gov`, without a key, in a few seconds. The first run loads
everything since 1990, later runs the last two years. New rates come in the evening of a working day in the US, so a daily schedule at 23:00 UTC fits. In a closed
network, set `OLH_TREASURY_URL` to a mirror that answers at `/<year>/all`. Rates that were set aside are in `slv_yields.rejects`.
The rates of the euro area come from `data-api.ecb.europa.eu`, all since 2004 at first. `OLH_EURO_YIELDS_URL` names a mirror, and the parameter `euro_area: false` leaves
them out.

## Farm goods (ADR-0122)
**Pipelines, Farm goods: Bronze → Silver → Gold** loads the USDA's file from `apps.fas.usda.gov`, without a key, in a few seconds. A new edition comes out around the
10th of a month, so a weekly schedule is enough: an edition that is loaded already is not stored again. The file starts in 1960; give `from_year` for more than the
years since 2000. In a closed network, set `OLH_USDA_PSD_URL` to a copy of the zipped file. Balances that were set aside are in `slv_agriculture.rejects`. The
newest market years are forecasts.

## Commodity prices (ADR-0121)
**Pipelines, Commodity prices: Bronze → Silver → Gold** loads the World Bank's workbook with monthly prices since 1960 from `thedocs.worldbank.org`, without a key, in a few
seconds. A new edition comes out in the first days of a month, so a weekly schedule is enough: an edition that is loaded already is not stored again. In a
closed network, set `OLH_COMMODITIES_URL` to a copy of the workbook, with an address that ends in `.xlsx`. Cells that were set aside are in
`slv_commodities.rejects`. To see what funds hold in the futures of the same goods, join `gld_commodities.dim_commodity.futures_market_code` to
`gld_positions.dim_market.market_code`.

## Futures positions (ADR-0120)
**Pipelines, Futures positions: Bronze → Silver → Gold** loads three years of the CFTC's weekly report from `publicreporting.cftc.gov`, without a key, in a few seconds.
The report comes out on Friday at 15:30 in Washington, a few days later around holidays. So after the first run, schedule it for Saturday with `weeks` = 8: that
also picks up corrections, and Gold still compares with all loaded reports. `weeks` = 2200 loads everything since 1986. In a closed network, set `OLH_CFTC_URL` to
a mirror. Rows that were set aside are in `slv_positions.rejects`. For a sum over markets, leave out those with `is_consolidated`.

## Crypto futures (ADR-0118)
**Pipelines, Crypto: Bronze → Silver → Gold** loads 90 days of prices and funding rates of the 10 most traded coins from `api.hyperliquid.xyz`, without a key. The first
run takes about two and a half minutes, because the exchange limits how much an address can ask for. For a daily schedule, use a time after 00:10 UTC with
`days` = 90: known funding rates are not loaded again. To follow the same coins every day, name them, such as `BTC,ETH,SOL`. In a closed network, set
`OLH_HYPERLIQUID_URL` to a mirror. Days that were set aside are in `slv_crypto.rejects`. Check the exchange's terms for your use and country. The
pipeline only reads: it knows no wallet and places no orders.

Each run also keeps the open interest of every coin and its funding rate at Binance and Bybit (ADR-0152). The exchange delivers these for now only, so the history starts with the first
run: turn on the pipeline's daily refresh to build it. A missed day cannot be loaded later.

## Real company filings (ADR-0117)
The SEC wants to know who runs a program that reads its data. So first add a line with your name or company and an e-mail address to `.env`, and run
`./olh up` again:

```
OLH_SEC_CONTACT="Example Ltd data@example.com"
```

Then start **Pipelines, Company filings: Bronze → Silver → Gold**. It loads the yearly and quarterly figures of all US listed companies for three years from `data.sec.gov`. The
first run takes about five minutes, because it also asks for ticker, industry, city and filings of the 300 largest companies, one by one. Later runs ask again only for the
filings (ADR-0148), which takes about two minutes; `filings: false` leaves them out. `gld_filings.fct_company_event` says what happened to a company, in plain words.
After an update to 1.28.0, run it once with as many `years` as you have, so that all of them get investments, dividends, buybacks, cash and debt (ADR-0149). For history, give `years` up to 20 (from
2009 on). A weekly schedule is enough. In a closed network, set `OLH_SEC_URL` to a mirror. Figures that were set aside are in
`slv_filings.figure_rejects`, with the reason. In `gld_filings.fct_company_quarter`, `is_calculated` marks quarters that no filing has by themselves: they are the
year without its other three quarters (ADR-0130). `quarters: false` leaves the quarters out. To start again, delete the tables of `brz_filings`, `slv_filings` and `gld_filings`.

To let the weekly check of this repository ask the SEC too, save the same text as the repository secret `SEC_CONTACT`. Without it, that check is left out.

## Trading of US stocks, large investors, insiders and private offerings (ADR-0154, ADR-0155, ADR-0195, ADR-0196)
All four ask `www.sec.gov` and need `OLH_SEC_CONTACT` as above. In a closed network, set `OLH_SEC_FILES_URL` to a mirror.

**US stock trading activity: Bronze → Silver → Gold** loads eight quarters at first. `quarters: 60` gets everything since 2012, about 20 MB to download for each. A new file comes some
weeks after a quarter. The dashboard template is **How US stocks are traded**.

**Fund holdings: Bronze → Silver → Gold** loads three quarters at first, each about 100 MB to download with three million holdings, and needs about 4 GB of free memory. Investors
have 45 days for a report, so a quarter is there about two months after its end. `slv_holders.rejects` has what was set aside, and `is_corrected` in `slv_holders.holdings` marks reports
that were a thousand times off. The dashboard template is **What large investors hold**.

**Insider trades: Bronze → Silver → Gold** (ADR-0195) loads eight quarters at first, about 10 MB to download for each. `quarters: 83` gets everything since 2006. A new file comes soon
after a quarter. The dashboard template is **What insiders buy and sell**.

**Private offerings: Bronze → Silver → Gold** (ADR-0196) loads eight quarters at first, about 4 MB to download for each. `quarters: 75` gets everything since 2008. The more quarters are
loaded, the more later notices find their first one, so the more new money is known. The dashboard template is **Who raises private money**.

To start again, delete the tables of their `brz_`, `slv_` and `gld_` schemas.

## Real weather data (ADR-0115)
Start **Pipelines, Weather: Bronze → Silver → Gold**. The first run loads a year for 52 US cities from `www.ncei.noaa.gov` in under a minute. Then add a
daily schedule with `days` = 30: NOAA is about ten days behind and corrects values later, and loading days again replaces them. For other
places, give the ids of US stations (`USW…` or `USC…`) from NOAA's
[station list](https://www.ncei.noaa.gov/pub/data/ghcn/daily/ghcnd-stations.txt). In a closed network, set `OLH_WEATHER_URL` to a mirror of the service.

Values that are set aside are in `slv_weather.daily_rejects`, with the reason. To start again, delete the tables of `brz_weather`, `slv_weather` and
`gld_weather`.

## Domain applications (ADR-0023)
- **Pipelines, Numerai Classic: raw → clean → features** downloads the newest 52 dates of the tournament from Numerai into your installation (ADR-0119). No key is
  needed. [Numerai's terms](https://numer.ai/terms) apply to you: do not pass the data on, so restrict the schemas `brz_numerai`, `slv_numerai` and `gld_numerai` when
  people outside can sign in. For a weekly schedule use Saturdays: only the live date and dates without a target are loaded again. A larger
  `feature_set` needs more memory; choose fewer `dates` with it. When you upgrade from a version before 1.19, the first run removes the rows that those versions made
  up. Train models with `train_tabular` on `gld_numerai.fct_tournament_features` with `embargo` = 13, because the target looks 60 working days ahead.
- Submissions to Numerai are **disabled by default**. `OLH_NUMERAI_SUBMISSIONS_ENABLED` (default `false`) only changes
  the refusal message of `numerai_submit`: this release contains no upload client, so every attempt fails and is
  audited as a pipeline run. Do not set the flag in a deployment that has no reviewed upload path.

## Tracing (ADR-0038)
- `./olh tracing enable` starts Jaeger (in-memory, UI at `http://127.0.0.1:16686`) and points the API, Dagster runs
  and Polaris at it; `./olh tracing disable` turns it off. To use your own backend instead, set
  `OLH_OTEL_ENDPOINT=http://collector:4318` (OTLP/HTTP) in `.env`, and for Polaris `OLH_POLARIS_OTEL_DISABLED=false`
  and `OLH_POLARIS_OTEL_ENDPOINT=http://collector:4317` (OTLP/gRPC), then `./olh up`.
- Spans: `GET /api/...` per request (route template, `enduser.id`, `olh.role`), `duckdb select|insert|...` per
  statement (`olh.rows`, `olh.query_id`), `pipeline <name>` per run with `step <name>` children, and Polaris' spans.
  Find a run's trace by the tag `olh.run_id`. SQL text, parameters and user names are never recorded.
- `OLH_OTEL_SAMPLE_RATIO` (0–1, default 1) samples whole traces. Jaeger's UI has no login: keep `OLH_BIND` local.

## Metrics and alerts (ADR-0028)
- `GET /api/metrics` serves Prometheus metrics to `Authorization: Bearer $OLH_METRICS_TOKEN` (in `.env`, added by
  `./olh up`) or to an admin. Example: `curl -s -H "Authorization: Bearer $OLH_METRICS_TOKEN"
  http://127.0.0.1:8000/api/metrics`.
- The full profile runs Prometheus on `http://127.0.0.1:9090` (loopback only; it has no login) with starter alert
  rules in `infra/compose/prometheus/alerts.yml`. Retention: `OLH_PROMETHEUS_RETENTION` (default `15d`).
- Rotate the token by editing `OLH_METRICS_TOKEN` in `.env` and running `./olh up` (API and Prometheus restart).
- Useful queries: `olh_pipeline_last_run_success == 0`, `olh_runs_oldest_queued_age_seconds`,
  `histogram_quantile(0.95, sum by (le, route) (rate(olh_http_request_duration_seconds_bucket[5m])))`.

## Tell people when something fails (ADR-0202)
Settings → **Notifications** (admins): choose where to send, give it a name and the address, and tick what to tell. A test message goes out at once. Messages say what happened and link to the page, without data or error texts.

| Send to | What you need |
|---|---|
| Slack | An app with an [incoming webhook](https://api.slack.com/messaging/webhooks); paste its URL |
| Mattermost | Integrations → Incoming webhooks; paste its URL |
| ntfy (phone and desktop) | The URL of a topic on your own server or on ntfy.sh. Topics on ntfy.sh are public to whoever knows the name, so choose a long one or use an access token |
| E-mail | A mail server with TLS (port 587 or 465), user name, password, sender and recipients |
| Webhook | A URL that takes a JSON POST: `{type, timestamp, data:{title, text, url}}`. With a secret it is signed as in [Standard Webhooks](https://www.standardwebhooks.com) |

- Links start with `OLH_PUBLIC_URL`, or else with the address the admin had open when adding the destination.
- Told are scheduled and triggered runs that failed for good, the same failure once a day, alerts whose owner ticked the box beside them on the page Metrics, and answers to
  scheduled questions whose owner ticked the box beside them on the page Assistant. Neither the question nor the answer is in the message.
- If a message does not arrive, it is tried again for about two and a half hours, and the page says why.
- **Stop:** Pause or Delete. What happened while it was paused is not told later. Pause the destinations of a restored copy that runs next to the original.

## Follow the changes of a PostgreSQL table (ADR-0200)
`ingest_sql` never learns that a row was deleted. `ingest_changes` does: the first run copies the table, each later run brings in what was added, changed or deleted. The owner of the database prepares it once:

```sql
ALTER SYSTEM SET wal_level = 'logical';            -- then restart the database; hosted ones have a setting for it
ALTER ROLE lakehouse_reader REPLICATION;           -- hosted databases have a role to grant, such as rds_replication
GRANT SELECT ON public.orders TO lakehouse_reader;
CREATE PUBLICATION openlakehouse FOR TABLE public.orders;
ALTER SYSTEM SET max_slot_wal_keep_size = '20GB';  -- advised: a slot that nobody reads can then not fill the disk
```

Then add the connection, open **Ingest data**, choose the SQL database, tick **Follow changes and deletions** and save it with a schedule. If something is missing, the run says which command to run.

- The database keeps its log until the next run. If no run comes for long and the limit above is reached, the next run copies the table again.
- **Stop:** run `ingest_changes` with the same parameters and `stop` on, and delete the schedule. Do this also before you drop the Bronze table or the connection. If it is too late for that, the owner finds the slot with
  `SELECT slot_name, active FROM pg_replication_slots` and removes it with `SELECT pg_drop_replication_slot('olh_...')`.
- After a restore of a backup next to the original, turn off the schedule in one of the two: they would take each other's changes.
- **Go back:** the versions before each run are on the table's page, as for every table.

## File-arrival triggers (ADR-0031)
- Schedules → Trigger: File arrival, or `POST /api/schedules` with `"watch_path": "landing/orders/*.csv"` and a
  pipeline that takes `source` (e.g. `ingest_file` with `target_namespace`, `target_table`, `mode`). Upload files
  with the Files page or `POST /api/files/landing` (`folder=orders`).
- The folder is listed every `OLH_SENSOR_INTERVAL_S` (default 30 s). Files present when the schedule is created are
  not ingested; each later file runs once, oldest first, one run at a time. `pending_files` shows the queue.
- Re-uploading a file under the same name while it is still in the folder does not re-run it; delete it first, or
  use a new name. Archive processed files periodically: at most 10,000 files are tracked per schedule.

## Workspace assistant (ADR-0030)
- Off by default. `./olh assistant enable [small|medium|large|MODEL]` adds `OLH_ASSISTANT_ENABLED=1`,
  `OLH_ASSISTANT_URL=http://ollama:11434/v1` and `OLH_ASSISTANT_MODEL` to `.env`, starts Ollama (`assistant` profile,
  no published port) and downloads the model (needs internet once). Without a model it picks the tier that fits the
  host's RAM and sets `OLH_ASSISTANT_MEM_LIMIT` (8g, 26g or 44g); tiers, sizes and free cloud fallbacks are in
  [ai-models.md](ai-models.md) (ADR-0044). `./olh assistant pull` downloads it again; `./olh assistant disable`
  turns it off (the model volume `ollama-models` is kept).
- Any other OpenAI-compatible endpoint works: set `OLH_ASSISTANT_URL` (and `OLH_ASSISTANT_API_KEY` if it needs one)
  in `.env` and run `./olh up`. The two helpers in the SQL editor (suggest and
  explain) send it the question and the names and types of up to `OLH_ASSISTANT_MAX_TABLES` (8) readable tables' columns, never
  rows. **The Assistant page and the home page send it table rows too**, because the assistant reads the results of its own
  read-only queries. So whoever runs the server at `OLH_ASSISTANT_URL` sees them: use a local model for data that must not
  leave the machine. The page says what is sent, and to which server.
- Cloud fallbacks (`OLH_ASSISTANT_FALLBACKS`) get no rows, and no earlier answers that rest on rows, unless
  `OLH_ASSISTANT_CLOUD_ROWS=true` (ADR-0255).
- Suggestions of the SQL editor's helpers are checked (one read-only query, only tables from the prompt) and not run by them.
  Calls are audited as `assistant.sql` and `assistant.explain`. `OLH_ASSISTANT_TIMEOUT_S` (default 120) bounds a call.

## Single sign-on (OIDC, ADR-0032)
- Off by default. Register the workspace as a **confidential** OpenID Connect client in your identity provider with
  the redirect URI `https://<workspace host>:<OLH_WEB_PORT>/api/auth/oidc/callback` (PKCE S256), then set in `.env`
  and run `./olh up`:
  ```
  OLH_OIDC_ISSUER=https://idp.example.com/realms/acme      # must equal the ID token's "iss"
  OLH_OIDC_CLIENT_ID=openlakehouse
  OLH_OIDC_CLIENT_SECRET=...
  OLH_OIDC_REDIRECT_URL=https://lakehouse.example.com:8443/api/auth/oidc/callback
  # OLH_OIDC_DISCOVERY_URL=...   only if the API must reach the provider at another address than the issuer
  # OLH_OIDC_DISPLAY_NAME=Acme SSO   label on the login button
  ```
- Roles come from a token claim, `groups` by default (`OLH_OIDC_ROLE_CLAIM`), at every sign-in, through
  `OLH_OIDC_ROLE_MAP` (default `olh-admins=admin,olh-engineers=engineer,olh-analysts=analyst,olh-viewers=viewer`).
  The highest mapped role wins. Users with no mapped group are refused unless `OLH_OIDC_DEFAULT_ROLE` is set.
  The username is `preferred_username` (`OLH_OIDC_USERNAME_CLAIM`).
- Keycloak: create the groups, add a "Group Membership" mapper to the client (claim name `groups`, added to the ID
  token; "Full group path" on or off both work). `infra/compose/fixtures/keycloak-realm.json` is a working example
  realm (test credentials only: never use it as is).
- Accounts are created on first sign-in. An SSO user has no workspace password; admins can disable it (that wins
  over the provider) but not change its role or password. A local account with the same username is never linked:
  that sign-in is refused. The local admin keeps password login, so a provider outage does not lock you out.
- Events: `auth.sso`, `auth.sso.provision`, `auth.sso.role`, `auth.sso.bind`, `auth.sso.logout`, `auth.login`,
  `auth.logout`.

## SCIM provisioning and single logout (ADR-0039)
- **Sign out** in the user menu ends every session of that user (all browsers and notebook tokens; API tokens stay
  valid). For single sign-on users the browser then goes to the provider's logout page, which returns to `/login`;
  allow `https://<workspace host>:<OLH_WEB_PORT>/login` as a post-logout redirect URI in the provider.
- **Back-channel logout**: set the client's back-channel logout URL to
  `https://<workspace host>:<OLH_WEB_PORT>/api/auth/oidc/backchannel-logout` (or `http://api:8000/...` when the
  provider runs on the compose network). Signing out at the provider, or an admin ending the user's provider
  sessions, then ends the workspace sessions within seconds. Keycloak: client > Advanced > "Backchannel logout URL",
  "Backchannel logout session required" may stay on.
- **SCIM**: set `OLH_SCIM_TOKEN` to a long random value (`python3 -c 'import secrets;print(secrets.token_urlsafe(32))'`)
  and `./olh up`; in the provider, configure SCIM 2.0 with base URL `https://<workspace host>:<OLH_WEB_PORT>/api/scim/v2`
  and that bearer token. Push the groups named in `OLH_OIDC_ROLE_MAP`: membership decides the role (highest wins).
  A user without a mapped group, or deactivated, is disabled and signed out; deleting a user disables it for good
  (the username stays reserved). Provisioned users sign in with single sign-on; the first sign-in binds the account.
- Admin disable and admin password resets also end the user's sessions.
- Events: `scim.user.create`, `scim.user.update`, `scim.user.access`, `scim.user.delete`, `scim.group.*`,
  `scim.auth` (refused token).

## Persistence
Docker volumes `<project>_pg-data` (control plane, Polaris and MLflow metadata), `<project>_rustfs-data`
(warehouse objects and MLflow artefacts), `<project>_api-data`, `<project>_notebooks-data` (notebook files). Startup is ordered by health checks; database
migrations run automatically at API start; Polaris bootstrap and catalog setup are idempotent.
Pipeline runs interrupted by a restart are marked failed and can be re-run (runs are idempotent).
The `platform_backup` pipeline always runs in the API process, also in the full profile (ADR-0024): it needs the
notebook agent and the backup volume, which the Dagster code location does not have.

In the full profile, runs launched on Dagster are instead reconciled with Dagster's run status at API
start and on every scheduler tick: still running in Dagster → left alone; finished in Dagster without
a recorded result (worker crash, terminated run) → failed, and the run's retry policy applies.

## Backup and restore (ADR-0024)
```bash
scripts/backup.sh                              # starts the platform_backup pipeline, waits, downloads the archive
scripts/restore.sh backups/olh-<ts>.tar.gz.enc --name olh-restore --port-offset 100
```
`scripts/backup.sh` starts the same `platform_backup` pipeline the scheduler runs, so each backup is a recorded
run with step logs. It prints the path of `backups/olh-<UTC timestamp>.tar.gz.enc` as its last line. Schedule it
through the normal schedules API (pipeline `platform_backup`) for regular backups; the server keeps the newest
`OLH_BACKUP_RETENTION` archives (default 7).

The archive contains pg_dumps of the control-plane, Polaris and MLflow databases, a checksummed copy of the
warehouse bucket (including MLflow artefacts under `mlflow/`) and the notebook files. It is encrypted with
AES-256-GCM using `OLH_BACKUP_KEY` from `.env`. No plaintext archive is written to the host or to the backup volume.
It does **not** contain `.env`.

**Keep `OLH_BACKUP_KEY` separate from the archives.** `./olh init` and `./olh up` generate it when missing. Without
the key, no archive can be restored. Store a copy of `.env` (or at least that line) somewhere other than `backups/`.

Restores go to an isolated compose project (own network, volumes, ports) using the same `.env`, so the original
deployment keeps running. Restore decrypts the archive inside the API image. To replace the main deployment:
`./olh destroy`, then restore with `--name openlakehouse --port-offset 0`.
Do not run table maintenance with `dry_run=false` (snapshot expiry, orphan cleanup) while a backup is running;
snapshots expired before a backup are not in it (see Table maintenance).
`scripts/acceptance.sh` exercises backup + isolated restore automatically.
A lost catalog alone does not need a backup: see "The catalog is unavailable" in the [runbook](runbook.md) (ADR-0182).

## Credential rotation
- Catalog service principals: `docker compose -p openlakehouse -f infra/compose/docker-compose.yml exec api openlakehouse-api rotate-catalog-credentials`
  (or `POST /api/admin/rotate-catalog-credentials` as admin). Engines reconnect automatically.
- User passwords: Settings → Users (admin) or `PATCH /api/users/{id}`.
- Connection secrets (ingestion sources): `PATCH /api/connections/{id}` with a new `secret`
  (engineer+); schedules keep working because they reference connections by name.
- `OLH_JWT_SECRET`: changing it logs everyone out and makes stored service secrets unreadable;
  after changing it, run the rotation command above and re-enter every connection secret.
- Polaris root / RustFS root / Postgres passwords: change in `.env` and in the respective service
  (procedure to be scripted in M6).

## Supply chain (ADR-0024)
```bash
scripts/supply-chain.sh      # SBOM, licence policy, secret scan; writes reports/supply-chain/
```
- **SBOM**: CycloneDX 1.6 JSON of the locked Python environment (`.venv`, from `uv sync --frozen`), written to
  `reports/supply-chain/sbom-python.cdx.json`. Scanner pinned: `cyclonedx-bom==7.2.1`.
- **Licence policy**: fails on AGPL, SSPL, Business Source / BSL, Elastic (ELv2) and GPL licences in the dependency
  tree (`docs/research/licensing.md`). LGPL is allowed and reported. A reviewed exception list lives in the script
  (currently `docutils`: dual-licensed, GPL classifier only). Components with no licence in their metadata are
  listed for manual review. The summary is `reports/supply-chain/licences.json`.
- **Secret scan**: `detect-secrets==1.5.0` against `.secrets.baseline`. The baseline holds reviewed findings only
  (synthetic test values, keyword names and the local development database URL). A new finding fails the script.
  Update the baseline only after reviewing the finding.

## Vulnerability scanning (ADR-0037)
```bash
python3 scripts/vuln_scan.py deps                                  # Python lock (pip-audit) + web lock (npm audit)
python3 scripts/vuln_scan.py images api=openlakehouse/api:dev ...  # built images (Grype; needs docker)
```
- Fails on a vulnerability that has a fixed version (Python: any severity; npm and images: high or critical).
  Vulnerabilities with no fix are printed as notes. Reports: `reports/supply-chain/vulns-*.json`.
- To fix: upgrade (`uv lock --upgrade-package <name>`, `npm install <name>@<version>`, a newer base tag), or, for a
  false positive or a risk that does not apply, add an entry to `scripts/vuln-exceptions.json` with a reason and a
  `review_by` date. Expired entries fail the scan.
- Images apply `apt-get upgrade` / `apk upgrade` at build time, so rebuilding picks up the distribution's fixes.
  Grype downloads its vulnerability database on each run (network needed).

## Upgrades
Pin a new version in `.env` (`OLH_VERSION`) or pull new code, then `./olh backup && ./olh up`.
Migrations are forward-only via Alembic. Third-party images are pinned in
`infra/compose/docker-compose.yml`; bump them deliberately and run `scripts/acceptance.sh`.
- Polaris 1.9 needs JDBC schema v6. Deployments first started on Polaris 1.8.0 (every OpenLakehouse release so far)
  already have it; check with `SELECT * FROM polaris_schema.version` in the `polaris` database (expect 6).
- Polaris 1.10 (OpenLakehouse 1.17.0) uses the same schema v6. Tested on one database: 1.9.1, then 1.10.0, then 1.9.1 again, with the catalogs
  made on either version readable on the other. Going back needs no migration.
- Trino 484 has no `run-trino` script and names the S3 setting `fs.s3.enabled`. If you mount your own Trino files, set
  `node.id=${ENV:HOSTNAME}` in `node.properties` and rename `fs.native-s3.enabled` in the catalog files.

## Remote access (ADR-0024)
Every browser origin is HTTPS. Clients use the web TLS port (`https://<host>:8444` by default) and trust the local CA
that `./olh up` exports to `.tls/<project>/ca.crt` (`./olh tls-ca` prints its path). Plain HTTP on the web port only
redirects. The API's plain-HTTP port is bound to `127.0.0.1` for local tools.

To serve a different host name, set `OLH_TLS_HOSTS` (comma-separated names and IPs) and run `./olh tls-rotate`,
which issues a new web certificate from the same CA and restarts the web proxy. Rotating the CA itself is a deliberate
operator action; clients must then trust the new `ca.crt`.

Keep Polaris, RustFS and the API on the private network unless engines outside the host need them. Put a reverse
proxy in front only when you need one in addition to the built-in TLS front door.

## Currencies of the world (ADR-0164)
**Pipelines, Currencies of the world: Bronze → Silver → Gold** loads two files, 17 MB, from `data.bis.org`, without a key. They unpack to 750 MB, which is read in parts, so it needs little memory. The
BIS updates them every week or two, and a file that is loaded already is not stored again. In a closed network, `OLH_BIS_URL` is the folder with these files and those of the central banks. "The exchange
rates of the months and the years do not fit together" says that a file is not complete: Gold keeps the last good load. The dashboard template is **Currencies of the world**. To start again, delete the
tables of `brz_currencies`, `slv_currencies` and `gld_currencies`.

## US government grants (ADR-0166)
**Pipelines, US government grants: Bronze → Silver → Gold** asks `api.usaspending.gov` for the sums of the last 10 fiscal years, without a key, in about five minutes; the weekly refresh asks for the
newest three only. `years`, `end_year`, `is_complete` and `OLH_USASPENDING_URL` work as for the contracts. Amounts are what was promised in the year, and below zero where more was taken back than
promised. Compare states with `other_usd_per_person`: most of the grants of a state are its Medicaid. Recipients are there since 2023. "2026 is not complete" in
the log names a large agency that has not published: the dashboard stays at the year before. "The sums by month, agency and place do not fit together" says that an answer is not complete: Gold keeps the last good load, and the next run asks again. The dashboard template is **US government grants**.

## What countries owe (ADR-0168)
**Pipelines, What countries owe: Bronze → Silver → Gold** loads three files, 2 MB, from `data.bis.org`, without a key, in a few seconds. The BIS updates them four times a year, about five months after
the end of a quarter, and a file that is loaded already is not stored again. `OLH_BIS_URL` works as for the central banks. Leave groups such as the euro area out of a ranking with
`dim_country.is_group`. "The debts of the sectors do not fit together" says that a file is not complete: Gold keeps the last good load. The dashboard template is **What countries owe**. To start again,
delete the tables of `brz_credit`, `slv_credit` and `gld_credit`.

## US flights (ADR-0171)
**Pipelines, US flights: Bronze → Silver → Gold** loads the newest 13 months from `transtats.bts.gov`, without a key, a file of 30 MB for each, in about four minutes. `months` can be up to 120, and
`end_month` such as `2019-12` loads an older year; what was loaded before stays. A month comes about six weeks after its end. The weekly refresh asks for three months and downloads only those that
changed. A month takes about 60 MB of storage in all three layers. In a closed network, set `OLH_FLIGHTS_URL` and `OLH_AIRPORTS_URL` to mirrors. "The delays do not fit their causes" says that a file is
not complete: Gold keeps the last good load. The dashboard template is **US flights**. To start again, delete the tables of `brz_flights`, `slv_flights` and `gld_flights`.

## US small business loans (ADR-0172)
**Pipelines, US small business loans: Bronze → Silver → Gold** loads six files, together 1 GB, from `data.sba.gov`, without a key, in about a minute with a fast connection. It takes 90 MB of storage and
needs 3 GB of memory. A new edition comes about a month after each quarter and replaces the old one; until then the weekly refresh only reads the catalogue. In a closed network, set `OLH_LOANS_URL` to a
mirror with the same paths, `data.json` among them. "Has no 7a file for the fiscal years from ..." says that the site lists its files in another way: Gold keeps the last good load. The dashboard template is
**US small business loans**. To train a model that predicts which loan fails, use `gld_loans.fct_loan` with the target `is_charged_off`, loans that are at least ten years old, and only columns that are
known at the approval: not `term_months` (see its description), `outcome`, `is_paid_out`, `first_paid_out_on`, `paid_in_full_on`, `charged_off_on`, `charged_off_usd` or `is_resold`. To start again, delete the tables of `brz_loans`,
`slv_loans` and `gld_loans`.

## Medicare and Medicaid (ADR-0175)
**Pipelines, US Medicare and Medicaid: Bronze → Silver → Gold** loads five files, together 100 MB, from `data.cms.gov`, without a key, in about a minute. It needs 1.5 GB of memory. The figures by year come once a
year, about 18 months after its end; the newest quarters of Part D come every three months. Until then the weekly refresh only reads the catalogue. In a closed network, set `OLH_MEDICARE_URL` to a mirror with
the same paths, `data.json` among them. "Has no file for ..." says that the site gave a dataset another title, and "do not add up" that the parts and the whole of an edition differ: Gold keeps the last good
load. The dashboard template is **Medicare and Medicaid**. Two things to know when you read the figures: rebates of the makers are not taken off, and payments for care are only those for people in Original
Medicare, not in private plans. To start again, delete the tables of `brz_medicare`, `slv_medicare` and `gld_medicare`.

## US election money (ADR-0176)
**Pipelines, US election campaign money: Bronze → Silver → Gold** loads 51 files, together 170 MB, from `www.fec.gov`, without a key, in about two minutes. `first_cycle` (default 2008) sets the first election
year; from 2022 on it is a third of that. The weekly refresh asks for every file, and the site sends only those that changed. The site forwards to a storage of the US government at Amazon
(`*.s3-us-gov-west-1.amazonaws.com`), so a closed network has to allow both, or set `OLH_ELECTIONS_URL` to a mirror with the same paths below `files/bulk-downloads/`. "No campaign is larger than any before"
says that somebody filed a made-up campaign that is not on the list of the FEC yet: Gold keeps the last good load until it is. Payments that were not counted are in `slv_elections.rejects` with the reason.
The dashboard template is **Money in US elections**. The law forbids to use the names of private donors for sales, so they are not loaded; do not add them for that. To start again, delete the tables of
`brz_elections`, `slv_elections` and `gld_elections`.

## US road deaths and vehicle recalls (ADR-0181)
**Pipelines, US road deaths and vehicle recalls: Bronze → Silver → Gold** loads 52 files, together 640 MB, from `static.nhtsa.gov`, without a key, in about four minutes. `first_year` (default 1975) loads fewer
years of crashes. The weekly refresh asks for every file, and the site sends only those that changed: the recalls, which change every day, and now and then a year of crashes. A year of crashes comes in the
spring of the second year after it. In a closed network, set `OLH_ROADS_URL` to a mirror with the same paths. "The files do not fit together" says that a file is not complete: Gold keeps the last good load.
The dashboard template is **Road deaths and recalls**. Deaths for each 100,000 people need `us_counties_medallion`; run it first, or this pipeline again after it. Two things to know when you read the figures: only crashes in which somebody died are in the source, and the number of units of a recall stands for all its
models together. To start again, delete the tables of `brz_roads`, `slv_roads` and `gld_roads`.

## US air quality (ADR-0184)
**Pipelines, US air quality: Bronze → Silver → Gold** loads 95 files, together 210 MB, from `aqs.epa.gov`, without a key, in about three minutes. `first_year` (default 1980) loads fewer years. The source
publishes new files about twice a year, in summer and in December. The weekly refresh asks for each file and loads only those that changed. In a closed network, set `OLH_AIR_URL` to a mirror with the same
files. The dashboard template is **Air quality in the USA**. "does not fit to the categories of the source any more" says that the EPA changed the index: look at its categories before you change ours. "name
stations that are not in the file of stations" can happen while the source is replacing its files: run it again a day later. Gold keeps the last good load in both cases. To compare years, use `fct_trend` with
one value of `since`, because stations came and went. To start again, delete the tables of `brz_air`, `slv_air` and `gld_air`.

## US moves and incomes (ADR-0186)
**Pipelines, US moves and incomes: Bronze → Silver → Gold** loads 77 files, together 490 MB, from `www.irs.gov`, without a key, in one or two minutes. `first_year` (default 2012) loads fewer years. The
Internal Revenue Service adds a year of moves about once a year, in autumn, and a year of incomes some months later. The weekly refresh asks for each file and loads only those that changed. A year is loaded when all its files are
there. In a closed network, set `OLH_MOVES_URL` to a mirror with the same files. The dashboard template is **Moves and incomes in the USA**. "do not add up", "differ" and "does not know" say that the source
changed its files: Gold keeps the last good load. `year` is the year of the second of two tax returns for a move, and the year in which the money was earned for an income. To start again, delete the tables
of `brz_moves`, `slv_moves` and `gld_moves`.

## US colleges (ADR-0187)
**Pipelines, US colleges: Bronze → Silver → Gold** loads one archive of 560 MB with a link on `collegescorecard.ed.gov`, from `ed-public-download.scorecard.network`, without a key, in about a minute. It needs 1 GB of
free space for temporary files. The Department of Education publishes a new archive a few times a year. The weekly refresh reads the page and loads only an archive that changed. `first_year` (default 1996)
keeps fewer years. In a closed network, set `OLH_COLLEGES_URL` to a page on a mirror, with the archive next to it and a link to it. The dashboard template is **Colleges in the USA**. `year` is the year in which
the school year begins. "lacks" says that the archive is not whole or has another format: Gold keeps the last good load. To start again, delete the tables of `brz_colleges`, `slv_colleges` and `gld_colleges`.

## US county profiles (ADR-0188)
**Pipelines, US county profiles: Gold → Gold** reads Gold tables of other pipelines and needs no internet. Run `us_counties_medallion` first. `moves_medallion`, `air_medallion`, `roads_medallion`, `hazards_medallion`,
`medicare_medallion` and `health_medallion` add their figures: the message of a run names those that are missing. The weekly refresh is on Friday, after the others. The dashboard template is **US county profiles**. To start again,
delete the tables of `gld_places`.

## US company profiles (ADR-0198)
**Pipelines, US company profiles: Gold → Gold** reads Gold tables of other pipelines and needs no internet. Run `filings_medallion` first. `trading_medallion` and `insiders_medallion` add their figures: the message of a
run names those that are missing. Industries, tickers and bad news are there for the companies whose details `filings_medallion` loaded (`details`). The weekly refresh is on Friday, after the others. The dashboard
template is **US company profiles**. To start again, delete the tables of `gld_companies`.

## US mortgages (ADR-0257)
**Pipelines, US mortgages: Bronze → Silver → Gold** asks the HMDA service of the Consumer Financial Protection Bureau, without a key. The first load is 3,350 small questions and takes about four minutes. It writes year by year, so a run that stops goes on where it was. The weekly refresh asks one question for each year, and reads a year again only when its numbers changed: lenders correct their reports for three years. In a closed network, set `OLH_MORTGAGES_URL` to a mirror that answers the same questions. The dashboard template is **US mortgages**.
A run that stops with "totals differ" means that the service has a new kind of loan, home or applicant: add it to `names.py`. To start again, delete the tables of `brz_mortgages`, `slv_mortgages` and `gld_mortgages`.

## Occupations and AI (ADR-0253)
**Pipelines, Occupations and AI: Bronze → Silver → Gold** loads the O*NET database (16 MB) and three small files of the Anthropic Economic Index, without a key, in about 20 seconds. The weekly refresh asks both for their version and reads only what is new. In a closed network, set `OLH_OCCUPATIONS_URL` to a page with a link to `db_<version>_csv.zip`, and `OLH_OCCUPATIONS_AI_URL` to a mirror of `https://huggingface.co` with the same paths. The dashboard template is **Occupations and AI**.
A run that stops with "the AI use is known for" means that O*NET has rewritten more than 30% of its tasks since the index was made. Gold keeps the version before. To start again, delete the tables of `brz_occupations`, `slv_occupations` and `gld_occupations`.

## Daily money of the US government (ADR-0251)
**Pipelines, Daily money of the US government: Bronze → Silver → Gold** loads the Daily Treasury Statement since October 2005 from the same service as the debt and the budget (`OLH_DEBT_URL`), without a key. The first load asks for about 50 pages and takes about three minutes, because the service needs 2 to 4 seconds for each. Later loads ask for the newest year only and take half a minute. The statement of a day comes out on the next working day at 4 PM in Washington, and the refresh runs at 22:25 UTC on working days. The dashboard template is **Daily money of the US government**.
A run that stops with "the lines are not the total" changes nothing in Gold: the Treasury publishes a day in parts now and then. Run it again later. When the share of the theme `Other` grows, the Treasury has renamed a large line: add it to `flows_names.py`. To start again, delete the tables of `brz_government_cash`, `slv_government_cash` and `gld_government_cash`.

## What is in food (ADR-0250)
**Pipelines, What is in food: Bronze → Silver → Gold** loads three archives of the US Department of Agriculture without a key, 14 MB, in about 10 seconds. New ones come in April and October, and the weekly refresh reads only those. In a closed network, set `OLH_FOODS_URL` to a page with links to the same archives. The dashboard template is **What is in food**.
A run that stops with "is not complete" means that the source sent an archive without some of its files eight times. One of its servers had such a copy in December 2026. Run it again later. To start again, delete the tables of `brz_foods`, `slv_foods` and `gld_foods`.

## Hurricanes (ADR-0248)
**Pipelines, Hurricanes since 1851: Bronze → Silver → Gold** loads the records of the National Hurricane Center without a key: 11 MB for all past seasons, and a small file for each storm of this season. It takes about 15 seconds. The daily refresh reads only files that changed, which is mostly from May to November. In a closed network, set `OLH_HURRICANES_URL` to a copy of the folder with the files `hurdat2-*.txt`, and `OLH_HURRICANES_RECENT_URL` to one with the files `b*.dat`. The dashboard template is **Hurricanes**.
This is a record and not a forecast. For warnings go to [nhc.noaa.gov](https://www.nhc.noaa.gov/). To start again, delete the tables of `brz_hurricanes`, `slv_hurricanes` and `gld_hurricanes`.

## Who enters the USA by land (ADR-0247)
**Pipelines, Who enters the USA by land: Bronze → Silver → Gold** loads one table of 278,000 rows from the Bureau of Transportation Statistics without a key, in under half a minute. A new month comes about four weeks after its end. The weekly refresh asks if the table changed, and reads it only then. In a closed network, set `OLH_BORDERS_URL` to a copy of the table as CSV. The dashboard template is **Who enters the USA by land**.
A run that stops with "names that are not known" means that there is a new measure or state: add it to `names.py`. The warning "the newest month has most ports" means that some border crossings have not reported yet, so the newest month is too low. To start again, delete the tables of `brz_borders`, `slv_borders` and `gld_borders`.

## Who owns the wealth of the USA (ADR-0244)
**Pipelines, Who owns the wealth of the USA: Bronze → Silver → Gold** loads one archive of 1 MB from the Federal Reserve without a key, in seconds. The Board writes it anew each quarter, about eleven weeks after its end. The weekly refresh changes nothing if the archive is the same. In a closed network, set `OLH_WEALTH_URL` to a copy of `dfa.zip`. The dashboard template is **Who owns the wealth of the USA**.
A run that stops with "groups that are not known or missing" means that the Board changed its groups: add them to `names.py`. To start again, delete the tables of `brz_wealth`, `slv_wealth` and `gld_wealth`.

## Planets around other stars (ADR-0262)
**Pipelines, Planets around other stars: Bronze → Gold** asks the NASA Exoplanet Archive one question without a key and gets every confirmed planet, 1.4 MB, in a few seconds, by default on Wednesdays at 05:25 UTC. Each run replaces the list, because the archive corrects and withdraws planets. "Answers in a form that this pipeline does not know" means that the archive renamed a column or is in maintenance, and "delivers ... planets, and ... are here" that its answer was cut short: Gold keeps the last good load. A warning "the kinds of mass are known" means a new value in its column for where a mass comes from, which then stands in `mass_is` as the archive writes it. In a closed network, set `OLH_EXOPLANETS_URL` to a service that answers the same question. The dashboard template is **Planets around other stars**.

## Rockets, satellites and space debris (ADR-0241)
**Pipelines, Rocket launches and satellites: Bronze → Silver → Gold** loads GCAT, the catalogue of the astronomer Jonathan McDowell: five files of 30 MB together, without a key, in under a minute. The catalogue changes on most days. The weekly refresh reads only the files whose date changed. In a closed network, set `OLH_SPACE_URL` to a mirror with the same folders (`launch`, `tables` and `derived`). The dashboard template is **Rockets, satellites and space debris**.
A warning "every country has a name here" means that a country launched its first satellite: it has the name of the catalogue and no ISO code until it is in `places.py`. To start again, delete the tables of `brz_space`, `slv_space` and `gld_space`.

## Population of the world to 2100 (ADR-0240)
**Pipelines, Population of the world to 2100: Bronze → Silver → Gold** loads the World Population Prospects of the United Nations: three files of 120 MB together, without a key, in under a minute. There is a new edition every second year or so. The weekly refresh asks for the date of the files and reads them only when they changed; it still builds Gold again, so that "now" is the year of the run. In a closed network, set `OLH_POPULATION_URL` to a mirror with the same file names. The dashboard template is **Population of the world to 2100**, for a country of your choice.
"The countries together miss the world" means that the files are cut off or have another format: Gold keeps the last good load. To start again, delete the tables of `brz_population`, `slv_population` and `gld_population`.

## How the planet changes (ADR-0238)
**Pipelines, How the planet changes: Bronze → Silver → Gold** reads 40 small files without a key, in seconds. New months come in the middle of the month; the weekly refresh reads all files, because the agencies correct the newest months, and changes nothing if no line is new. In a closed network, set `OLH_GLOBAL_TEMPERATURE_URL`, `OLH_GASES_URL`, `OLH_SEA_ICE_URL` and `OLH_SEA_LEVEL_URL` to mirrors with the same folders. The dashboard template is **How the planet changes**.
"The halves of the planet do not fit" or a gap in a series means that a file was cut off or has another format: Gold keeps the last good load. The source of the sea level has published nothing after February 2025. To start again, delete the tables of `brz_planet`, `slv_planet` and `gld_planet`.

## US state profiles (ADR-0235)
**Pipelines, US state profiles: Gold → Gold** loads nothing itself. Run `us_counties_medallion` first, and the pipelines of households, businesses, homes, moves, air, roads, hazards, Medicare, health and climate for all 34 figures. A pipeline that has not run is named in the message of the run, and its figures stay empty. It runs after the others each Friday, takes seconds, and can be repeated at any time. The dashboard template is **US state profiles**. To remove it, delete the tables of `gld_state_profiles`.

## Country profiles (ADR-0203)
**Pipelines, Country profiles: Gold → Gold** reads Gold tables of other pipelines and needs no internet. Run `countries_medallion` first. The pipelines for electricity, emissions, credit, central banks, foreign holdings, AI models, conflicts, refugees, football, population and space add their figures: the message of a run names those that are missing. The weekly refresh is on Friday, after the others. The dashboard template is **Country profiles**. To start again, delete the tables of
`gld_country_profiles`.

## US health (ADR-0189)
**Pipelines, US health, causes of death and drug overdoses: Bronze → Silver → Gold** loads four data sets from `data.cdc.gov` without a key, 140 MB, in about a minute. The deaths from overdoses change each month,
those of counties and the death rates each quarter, and the measures of counties each December, as a data set of their own that the pipeline finds by its name. The weekly refresh asks for each data set and loads only
what changed. In a closed network, set `OLH_CDC_URL` to a mirror with the same paths: `/api/catalog/v1` and `/resource/<id>.csv`. The dashboard template is **Health in the USA**.
"indicators that are not known" says that the CDC renamed or added a drug: Gold keeps the last good load, and `DRUGS` in `domains/health` needs the new name. To start again, delete the tables of `brz_health`,
`slv_health` and `gld_health`.

## US regulations (ADR-0193)
**Pipelines, US rules, proposed rules and executive orders: Bronze → Silver → Gold** asks the Federal Register for its documents without a key. The first run takes a minute or two for 71,000 documents. Later runs ask only for
the last 100 days, because the source still completes those, for example with a longer time for comments. `reload` loads everything again, and `first_year` (2015) can go back to 1995. In a closed network, set
`OLH_FEDERAL_REGISTER_URL` to a mirror of `https://www.federalregister.gov/api/v1`. The dashboard template is **Rules of the US government**.
"executive orders are there, and their numbers say that there are" means that one is missing: the numbers have no gap. Gold keeps the last good load. Run it with `reload`. To search the summaries by meaning, use **AI columns**
on the page of `gld_regulations.fct_document` with a filter such as one department: the local model reads each row once.

## US businesses and jobs (ADR-0210)
**Pipelines, US businesses and jobs by industry: Bronze → Silver → Gold** loads three zip files for each year since 2012 from `www2.census.gov` without a key, 25 MB a year. All years take about a minute and a half and 3 GB of
memory. The Census Bureau tells a year about 18 months after its end, in June. The weekly refresh does nothing until then, and loads a year again when the Bureau corrects its files. `first_year` loads fewer years. In a closed
network, set `OLH_BUSINESS_URL` to a mirror with the same folders and lists of files. The dashboard template is **US businesses and jobs**.
"The places do not add up to the country" means that a file is not complete, and "have no name for" that the Bureau has a new list of industries. Gold keeps the last good load in both cases.

## War and organized violence (ADR-0215)
**Pipelines, War and organized violence: Bronze → Silver → Gold** loads one zip file (39 MB, 270 MB unpacked, in the temporary folder) and the monthly files from `ucdp.uu.se` without a key, in about 20 seconds. The weekly refresh does nothing until a file is new. In a closed network, set `OLH_CONFLICTS_URL` to a mirror with the page `/`, `ged/` and `candidateged/`. The dashboard template is **War and organized violence**.
"countries without a code" means that UCDP writes a country in a new way: add it to `domains/conflicts/src/openlakehouse_conflicts/countries.csv`. Gold keeps the last good load.

## Refugees and asylum (ADR-0217)
**Pipelines, Refugees and asylum: Bronze → Silver → Gold** loads four zip files with 3 MB from `api.unhcr.org` without a key, in about 20 seconds. The weekly refresh does nothing until the figures change: the end of a year is published in June, and its first half in autumn. In a closed network, set `OLH_REFUGEES_URL` to a mirror with `population/`, `asylum-applications/`, `asylum-decisions/` and `solutions/`. The dashboard template is **Refugees and asylum**.
"countries that have no name here" means that UNHCR has a new code: add it to `domains/refugees/src/openlakehouse_refugees/countries.csv`. Gold keeps the last good load.

## How Americans live (ADR-0232)
**Pipelines, How Americans live: Bronze → Silver → Gold** reads about 220 files of nine editions from `www2.census.gov` without a key, in about two minutes. It stops each file after the counties, so most of a file is never sent. The edition about one year comes in the autumn, the one about five years in the winter; the weekly refresh only looks at the lists of files until then. In a closed network, set `OLH_HOUSEHOLDS_URL` to a mirror with the same folders and lists of files. The dashboard template is **How Americans live**.
"Table ... has 0 columns of ..." means that the Bureau words a column differently in a new edition: change `PARTS` in `domains/households`. Gold keeps the last good load. To start again, delete the tables of `brz_households`, `slv_households` and `gld_households`.

## Prices of medicines (ADR-0228)
**Pipelines, Prices of medicines in US pharmacies: Bronze → Silver → Gold** loads one file for each year since 2013 (1.6 GB together, 130 MB at a time in the temporary folder) from `download.medicaid.gov` without a key, in about a minute. The weekly refresh loads only the file of this year, because its name has the day of the newest list. In a closed network, set `OLH_MEDICAID_URL` to a mirror of the catalogue (`api/1/metastore/schemas/dataset/items`) and `OLH_MEDICAID_FILES_URL` to one of the files. The dashboard template is **Prices of medicines in US pharmacies**.
"the longest step from one list to the next is 2 months" means that a file is not complete. Gold keeps the last good load.

## International football (ADR-0213)
**Pipelines, International football: Bronze → Silver → Gold** loads three files with 7 MB from `raw.githubusercontent.com` without a key, in a few seconds, and works out all ratings and forecasts anew. The weekly refresh runs on Monday, after the matches of a weekend. In a closed network, set `OLH_FOOTBALL_URL` to a mirror with `results.csv`, `goalscorers.csv` and `shootouts.csv`. The dashboard template is **International football**, where you choose two teams.
"were there before" means that the new list has less than 98% of the matches of the last one. Gold keeps the last good load.

## Descriptions after an update (ADR-0214)
A new version can have better descriptions of tables and columns. They arrive with the next run of each pipeline. A description that somebody edited in the Data Explorer stays.

## US nonprofits (ADR-0212)
**Pipelines, US nonprofits: Bronze → Silver → Gold** loads four files with 345 MB from `www.irs.gov` without a key, in half a minute. The IRS writes the list new every month, and the weekly refresh does nothing until then. In a closed network, set `OLH_NONPROFITS_URL` to a mirror with the files `eo1.csv` to `eo4.csv`. The dashboard template is **US nonprofits**.
"were there before" means that the new list has less than nine tenths of the last one, so a file is not complete. Gold keeps the last good load.

## New homes in the USA (ADR-0211)
**Pipelines, New homes in the USA: Bronze → Silver → Gold** loads a small text file for each year from `www2.census.gov` without a key, 86 files and 15 MB, in seconds. The Census Bureau adds a month about four weeks after its end, and a whole year in the spring after it. The weekly refresh loads only files that changed, and replaces the months so far. `first_year` loads fewer years. In a closed network, set `OLH_HOMES_URL` to a mirror with the same folders and lists of files. The dashboard template is **New homes in the USA**.
"The permits do not fit together" means that a file is not complete. Gold keeps the last good load.

## US climate since 1895 (ADR-0207)
**Pipelines, US climate since 1895: Bronze → Silver → Gold** loads ten files, 200 MB, from `www.ncei.noaa.gov` without a key. It takes about half a minute and 2 GB of memory. NOAA makes new files once a month, a few days after its
end. The weekly refresh does nothing until then. In a closed network, set `OLH_CLIMATE_URL` to a folder with the same files and a page that lists them. The dashboard template is **US climate since 1895**.
"is just replacing its files" means that some files are newer than others: run it again later. Gold keeps the last good load. To load everything again, delete `brz_climate.months_raw`.

## Security flaws and attacks (ADR-0204)
**Pipelines, Security flaws and attacks: Bronze → Silver → Gold** loads 250 MB from `nvd.nist.gov` on the first run, and small lists from `www.cisa.gov`, `epss.empiricalsecurity.com` and `cwe.mitre.org`, without a key. It takes a
few minutes and needs 3 GB of memory. The daily refresh loads only the years whose checksum changed. `first_file` keeps fewer years of CVE numbers. In a closed network, set `OLH_NVD_URL`, `OLH_KEV_URL`, `OLH_EPSS_URL` and
`OLH_CWE_URL` to mirrors. The dashboard template is **Security flaws and attacks**.
"is not the one of its checksum" means that the NVD was changing the file: run it again later. Gold keeps the last good load. To load everything again, delete the tables of `brz_vulnerabilities`.
To be told of new flaws in attacks on a product that you use, make a metric on `gld_vulnerabilities.fct_exploited` with an alert.

## AI models, chips and data centers (ADR-0194)
**Pipelines, AI models, chips and data centers: Bronze → Silver → Gold** loads seven files of Epoch AI, 10 MB, without a key, in seconds. The files change most days, and each run loads them all. In a closed network, set
`OLH_EPOCH_URL` to a mirror of `https://epoch.ai/data`. The dashboard template is **AI models and data centers**. The data is free to use with credit (CC BY 4.0): name Epoch AI where you show it. Results of other projects, which
the archive of benchmarks also holds with licences of their own, are not loaded.
"has no column" means that Epoch AI changed a file. Gold keeps the last good load. "every country is known" is a warning: a new country has a name but no code until `countries.py` has it.
To choose a model for the assistant of this installation, look at `gld_ai.dim_model` with `access = 'open'` and the `parameters` that fit your memory, and read its licence before you use it.
