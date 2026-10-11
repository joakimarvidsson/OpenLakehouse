# Progress log

Resume point for humans and agents. Newest first. Only list things as verified when a test or
command output proves them.

## Current state (2026-10-11)

**Milestone:** M0 complete except CI execution (no remote repository yet); M1 vertical slice
working and tested.

### Verified
- Fresh deploy of postgres 17.11 + RustFS 1.0.1 + Polaris 1.8.0 (JDBC) + API via Docker Compose
  (`./olh up`), with health-ordered startup and idempotent bootstrap.
- `uv run pytest apps domains` → 50 passed (SQL guard, auth/JWT/RBAC, secret encryption,
  synthetic fixtures determinism, Gold feature math against hand-computed values).
- `scripts/test-e2e.sh` against a clean stack → 24 passed: health, auth, project, namespace,
  Bronze→Silver→Gold pipeline, Silver validity, SQL, incremental watermark run, time travel,
  idempotent re-run, PyIceberg-vs-DuckDB cross-read, lineage/quality/OpenLineage, profile/search,
  CSV/Parquet export, overview/capabilities, and 9 security tests bypassing the UI
  (RBAC, SQL write attempts, engine escape hatches, audit, disabled users, reader principal vs
  Polaris REST, bad catalog creds, anonymous S3, vended credential scope).
- RustFS STS credential vending through Polaris works: vended read credentials can read the
  table prefix only and cannot write (test_02_security).
- Polaris root credentials no longer appear in bootstrap logs (passed via file).

### In progress
- Unified web UI (`apps/web`) — being built against `docs/api-contract.md`.
- Browser tests (`tests/browser`), restart persistence and isolated restore via
  `scripts/acceptance.sh` — written, to be run once the web image builds.

### Next (priority order)
1. Run `scripts/acceptance.sh` end to end; fix failures; commit.
2. Push to the GitHub repository once the owner names it; enable CI.
3. M2: Dagster integration (full profile) using the pipeline plugin contract; schedules,
   backfills, retries; dlt connectors (files, HTTP/REST, Postgres/MySQL); Pandera checks;
   Marquez + OpenLineage HTTP transport.
4. M3: Trino 483 + Spark 4.1 against Polaris, cross-engine write tests; notebooks; dashboards.

### Blockers / environment notes
- No GitHub repository attached yet; waiting for the owner to choose one. Everything is
  committed locally in `/home/user/openlakehouse` (git).
- Build sandbox has no GPU; GPU paths will be validated on the reference workstation.
- Sandbox egress uses a TLS-intercepting proxy: `.env` sets `OLH_BUILD_CA_BUNDLE`.

## History
- 2026-10-11 — M0 research (component matrix, licensing, 14 ADRs) and M1 slice implemented.
  Fixes found on the way: Polaris ≥1.8 JDBC needs `currentSchema`; pyiceberg partitioned writes
  need `pyiceberg-core`; DuckDB extensions must be baked into the image (no runtime downloads).
