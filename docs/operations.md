# Operator guide (lite profile)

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

## Persistence
Docker volumes `<project>_pg-data` (control plane + Polaris metadata), `<project>_rustfs-data`
(warehouse objects), `<project>_api-data`. Startup is ordered by health checks; database
migrations run automatically at API start; Polaris bootstrap and catalog setup are idempotent.
Pipeline runs interrupted by a restart are marked failed and can be re-run (runs are idempotent).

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
