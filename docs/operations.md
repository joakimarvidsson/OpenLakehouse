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
beyond the host without the reverse proxy + SSO planned for M6.

Memory, measured with `docker stats` (20 s samples) during `OLH_ACC_PROFILE=full scripts/acceptance.sh`
(e2e suite, synthetic data) on a 4 vCPU / 16 GB sandbox, peak per container:

| Container | Peak RSS | Profile |
|---|---|---|
| polaris | 381 MiB | lite |
| rustfs | 260 MiB | lite |
| api | 222 MiB | lite |
| postgres | 132 MiB | lite |
| web | 12 MiB | lite |
| dagster-code (incl. run workers) | 520 MiB | full |
| marquez | 329 MiB | full |
| dagster-daemon | 204 MiB | full |
| dagster-webserver | 139 MiB | full |
| marquez-web | 64 MiB | full |

The whole full stack peaked at ~2.2 GiB of container memory (host "used" ≤ 3.7 GiB); the lite
components account for ~1.0 GiB of that. Real pipelines need more: each Dagster run worker is a separate Python process that loads
the plugins (~300–500 MiB plus the data it processes), up to `OLH_MAX_CONCURRENT_RUNS` at once.
Recommended minimum: **lite 4 GB RAM, full 8 GB RAM** (ADR-0010's 32 GB figure is for the later
full profile with Trino/Spark). Marquez heap: `OLH_MARQUEZ_HEAP` (default 384m).

Backups (`./olh backup`) cover the control-plane and Polaris databases and the warehouse bucket. The
`dagster` and `marquez` databases are not backed up: the control plane is the run of record and keeps
every OpenLineage event (`GET /api/lineage/openlineage`), so Marquez can be re-fed after a restore.
A restored stack starts in the lite profile unless started with `--profile full`.

Switching profiles while runs are queued/running: runs launched on Dagster are reconciled only by an
API with `OLH_EXECUTOR=dagster`; let them finish (or cancel queued ones) before switching to lite.

## Persistence
Docker volumes `<project>_pg-data` (control plane + Polaris metadata), `<project>_rustfs-data`
(warehouse objects), `<project>_api-data`. Startup is ordered by health checks; database
migrations run automatically at API start; Polaris bootstrap and catalog setup are idempotent.
Pipeline runs interrupted by a restart are marked failed and can be re-run (runs are idempotent).
In the full profile, runs launched on Dagster are instead reconciled with Dagster's run status at API
start and on every scheduler tick: still running in Dagster → left alone; finished in Dagster without
a recorded result (worker crash, terminated run) → failed, and the run's retry policy applies.

## Backup and restore
```bash
./olh backup                                   # online; writes backups/olh-<ts>.tar.gz
scripts/restore.sh backups/olh-<ts>.tar.gz --name olh-restore --port-offset 100
```
The backup contains pg_dumps of both databases and a checksummed copy of the warehouse bucket.
It does **not** contain `.env`. Restores go to an isolated compose project (own network, volumes,
ports) using the same `.env` secrets, so the original deployment keeps running. To replace the
main deployment: `./olh destroy`, then restore with `--name openlakehouse --port-offset 0`.
Do not run snapshot expiry/orphan cleanup while a backup is running.
`scripts/acceptance.sh` exercises backup + isolated restore automatically.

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

## Upgrades
Pin a new version in `.env` (`OLH_VERSION`) or pull new code, then `./olh backup && ./olh up`.
Migrations are forward-only via Alembic. Third-party images are pinned in
`infra/compose/docker-compose.yml`; bump them deliberately and run `scripts/acceptance.sh`.

## Remote access
Not enabled by default. Put a TLS reverse proxy (e.g. Caddy, nginx) in front of `web:8080` only;
keep Polaris, RustFS and the API on the private network unless engines outside the host need them.
