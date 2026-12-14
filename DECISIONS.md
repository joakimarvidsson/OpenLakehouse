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
