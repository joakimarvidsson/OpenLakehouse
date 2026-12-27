# Recovery runbook

What to do when something breaks, symptom first. Each section says how to confirm the problem, how to fix it and how
to check the fix. Background is in [operations.md](operations.md); backups and restores in
[operations.md#backup-and-restore-adr-0024](operations.md#backup-and-restore-adr-0024).

Commands assume the repository root, the default compose project `openlakehouse` and `.env` next to `olh`.
`./olh compose ...` runs `docker compose` with the right project, files and profiles.

## Before anything breaks
- **Keep `.env` outside the host**, or at least `OLH_BACKUP_KEY`: without it no backup archive can be decrypted.
- **Schedule backups**: a schedule for the `platform_backup` pipeline (Pipelines page or the schedules API). The
  server keeps the newest `OLH_BACKUP_RETENTION` archives; copy them off the host (`scripts/backup.sh` downloads one).
- **Test a restore** now and then: `scripts/restore.sh <archive> --name olh-restore --port-offset 100` restores into
  an isolated project next to the running one. Remove it with
  `docker compose -p olh-restore -f infra/compose/docker-compose.yml down -v`.
- **Watch it**: `GET /api/metrics` with the bundled Prometheus and its alerts (full profile), or your own monitoring;
  `./olh status` and `GET /api/health` for a quick look.

## First look (any incident)
1. `./olh status`: which services are not `healthy`?
2. `curl -s http://127.0.0.1:8000/api/health | python3 -m json.tool`: the API's view of each dependency.
3. `./olh logs api` (or another service name): the first error, not the last.
4. `df -h` and `docker system df`: a full disk causes most "everything is broken" incidents.
5. The audit log (Settings → Audit, or `GET /api/audit`) for what changed recently and by whom.

## The disk is full
Symptoms: Postgres refuses writes, RustFS returns 500/507, builds fail with "no space left on device".
1. Free space without touching data: `docker builder prune -af`, `docker image prune -af` (unused images only).
2. Old backup archives: the server keeps `OLH_BACKUP_RETENTION` (default 7) in the backup volume; lower it and run a
   backup to prune, or delete old archives you have copied elsewhere.
3. Warehouse growth: run the `table_maintenance` pipeline (snapshot expiry, orphan cleanup, compaction) with
   `dry_run=true` first to see what it would remove.
4. `./olh up` and check `./olh status`. Interrupted pipeline runs are marked failed; re-run them (runs are idempotent).

## The API does not start
1. `./olh logs api`. Common causes:
   - **Database not reachable or wrong password**: check `postgres` is healthy and `OLH_PG_PASSWORD` in `.env` matches
     the database (it is set only when the volume is first created; changing `.env` later does not change it).
   - **Migration failed**: the log shows an Alembic error. Restore the last backup into an isolated project to keep
     a copy, then report the error with the log; do not edit the schema by hand.
   - **Polaris bootstrap failed**: see "The catalog is unavailable".
2. Run the migrations by hand to see the full error:
   `./olh compose run --rm --no-deps api openlakehouse-api migrate`.
3. Fix, then `./olh up`.

## Nobody can sign in
- **Local admin**: the first password is `OLH_ADMIN_PASSWORD` in `.env`. If it was changed and lost, set a new one
  from the host (it also re-enables the account and ends its sessions; audited as `user.password_reset`):
  `./olh compose exec api openlakehouse-api reset-password admin` (prompts twice). Works for any local account,
  not for single sign-on accounts.
- **Single sign-on fails for everyone**: the login page shows the provider error. Check the provider is reachable
  from the API (`OLH_OIDC_DISCOVERY_URL` or the issuer), the client secret and the redirect URL. The local admin
  still signs in with a password (keep that account).
- **"Signed out; sign in again"** right after signing in: the user's sessions were ended (sign out everywhere, an
  admin disable or password reset, SCIM deactivation, or the provider's back-channel logout). Signing in again works
  unless the account is disabled.

## A credential leaked
Act in this order; each step is audited.
- **A user's session or password**: disable the user (Settings → Users) or reset the password; both end all of the
  user's sessions at once (ADR-0039). For single sign-on users, also end their provider sessions.
- **An API token**: revoke it (Settings → API tokens); it is refused immediately.
- **The SCIM token** (`OLH_SCIM_TOKEN`): set a new value in `.env`, `./olh up`, update the provider.
- **The metrics token** (`OLH_METRICS_TOKEN`): same procedure; update the Prometheus scrape config.
- **Catalog service principals**: `./olh compose exec api openlakehouse-api rotate-catalog-credentials`, then
  `./olh compose restart api` (and `trino spark` in the full profile) so engines use the new secrets.
- **`OLH_JWT_SECRET`**: changing it signs everyone out and makes stored connection secrets unreadable. After
  changing it and `./olh up`: rotate catalog credentials (above) and re-enter every connection secret.
- **`OLH_BACKUP_KEY`**: archives made with the old key stay readable only with it. Set a new key, run a backup, then
  destroy old archives that someone else might hold.
- **The web server certificate key**: `./olh tls-rotate` issues a new certificate from the same CA.

## The catalog is unavailable (Polaris)
Symptoms: Data Explorer and SQL fail with catalog errors; `polaris` is unhealthy.
1. `./olh logs polaris`. Polaris keeps its state in the `polaris` Postgres database; if Postgres is healthy, a restart
   usually suffices: `./olh compose restart polaris`.
2. Bootstrap and catalog setup are idempotent: `./olh compose run --rm --no-deps api openlakehouse-api bootstrap`.
3. If the Polaris database is damaged or lost, the tables are not: every Iceberg table describes itself in the object
   storage. Start an empty database, keep the damaged one, and register the tables again (ADR-0182):
   ```bash
   ./olh compose stop api polaris
   ./olh compose exec postgres psql -U olh -d postgres \
     -c 'ALTER DATABASE polaris RENAME TO polaris_damaged' -c 'CREATE DATABASE polaris'
   ./olh compose exec postgres psql -U olh -d polaris -c 'CREATE SCHEMA polaris_schema'
   ./olh compose run --rm polaris-bootstrap
   ./olh up
   ./olh compose exec api openlakehouse-api rebuild-catalog            # lists what it found, changes nothing
   ./olh compose exec api openlakehouse-api rebuild-catalog --apply    # registers the tables
   ./olh compose restart api                                           # full profile: api trino spark
   ```
   - Rows, columns, comments of tables and columns, and all snapshots are as they were. Restricted schemas and shares
     come back too, because the platform keeps them in its own database. Comments of schemas come back with the next run
     of the pipeline that makes them.
   - **A table that was deleted comes back as well** if its files are still in the storage. Read the list first, and
     leave such tables out with `--skip gld_x.old_table` or a whole schema with `--skip sbx_x`.
   - A table that was renamed comes back under its first name.
   - To go back: stop `api` and `polaris`, rename the two databases the other way round, `./olh up`, then
     `rotate-catalog-credentials` and `rebuild-catalog --apply` (it renews the sign-ins of people), and restart `api`.
   - Single tables that are missing from a catalog that works can be registered the same way: start at `rebuild-catalog`
     and name them with `--only`.
4. If the files are damaged too, restore the last backup into an isolated project, check the tables there, then replace
   the deployment (see "Restore the whole platform").

## Object storage is unavailable or data is missing (RustFS)
1. `./olh logs rustfs` and `./olh status`. Without RustFS no table can be read or written.
2. A table reports missing files: someone ran orphan cleanup with too low an age, or files were deleted outside the
   platform. Time travel to an earlier snapshot may still work (`SELECT ... AT (VERSION => <snapshot>)`); otherwise
   restore the table's data from a backup into an isolated project and copy it back with SQL.
3. A lost `rustfs-data` volume means a full restore (below).

## A pipeline or schedule misbehaves
- **Runs stay queued**: check the run queue in Settings → Compute and the scheduler status in `GET /api/health`;
  `./olh compose restart api` resumes the queue (interrupted runs are marked failed; re-run them).
- **A run failed half-way**: runs are idempotent; re-run with the same parameters. Writes are Iceberg commits, so a
  failed run leaves no partial table version.
- **Full profile, Dagster**: `./olh logs dagster-daemon`; runs finished in Dagster without a result are marked
  failed at the next scheduler tick and their retry policy applies.

## Restore the whole platform
When volumes are lost or corrupted, or after moving to a new host.
1. Get the newest archive (`backups/olh-<ts>.tar.gz.enc`, or from your off-host copy) and the `.env` that holds its
   `OLH_BACKUP_KEY`. Put that `.env` in the repository root of a checkout of the same release.
2. Optional but recommended: restore into an isolated project first and look at it:
   `scripts/restore.sh backups/olh-<ts>.tar.gz.enc --name olh-restore --port-offset 100`.
3. Replace the deployment: `./olh destroy` (asks for confirmation; deletes the volumes), then
   `scripts/restore.sh backups/olh-<ts>.tar.gz.enc --name openlakehouse --port-offset 0`.
4. Check: `./olh status`, sign in, open a table in the Data Explorer, open a registered model, and run a small
   pipeline. Re-create schedules you added after the backup.
5. A restore does not bring back work done after the archive was taken, or anything outside the platform: `.env`
   must come from your own copy.

## After an incident
- Write down the timeline from the audit log and the run history.
- Make sure a backup schedule exists and that an archive from after the fix is off the host.
- If a fix needed a manual database change, open an issue: the platform should handle it.
