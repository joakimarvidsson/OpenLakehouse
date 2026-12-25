# 0014. Access control enforced by the catalog and by vended storage credentials

- Status: Accepted
- Date: 2026-10-11

## Context
UI-only restrictions are not security. Any user who can run SQL can try to write, and anyone who
reaches the catalog or object store directly can bypass the web app. We need enforcement at the
engine, catalog and storage layers, testable without the UI.

## Decision
1. **Platform roles** (`viewer < analyst < engineer < admin`) are enforced on every API route.
2. **Catalog principals per access level.** Bootstrap creates two Polaris principals:
   `olh_writer` (principal role `olh_writers` → catalog role `lakehouse_writer` with
   `CATALOG_MANAGE_CONTENT`) and `olh_reader` (`olh_readers` → `lakehouse_reader` with list/read
   privileges and `TABLE_READ_DATA` only). Engines used on behalf of analysts/viewers authenticate
   as `olh_reader`, so Polaris rejects commits, creates and drops even if SQL slips past the API.
   The Polaris root principal is used only for bootstrap and credential rotation.
3. **No static storage keys in engines.** Engines request `vended-credentials`; Polaris issues
   short-lived STS credentials from RustFS, scoped to the table location and to read-only for
   read principals. Verified in `tests/e2e/test_02_security.py`: writes and reads outside the table
   prefix are denied, anonymous access is denied.
4. **Engine hardening (DuckDB).** Local and HTTP file systems are disabled, extension autoload is
   off, configuration is locked, and engine-state statements (ATTACH, INSTALL/LOAD, SET, COPY,
   EXPORT, secrets) are rejected. Writes must target the `lakehouse` catalog. DuckDB needs local files for
   `CREATE TABLE … AS` on Iceberg, so since 1.7.0 the SQL service creates the table and fills it in two steps, and
   drops it when filling it fails.
5. Service principal secrets are stored Fernet-encrypted in the control-plane DB, keyed from
   `OLH_JWT_SECRET`; `openlakehouse-api rotate-catalog-credentials` rotates them.

## Consequences
- Two engine pools per API process (read and write).
- Granularity is catalog-wide in M1. Per-namespace grants, per-user principals (OIDC-federated in
  M6), row filters and column masks are **not** implemented and are marked unsupported.
- Polaris root credentials remain powerful; they live only in `.env` and the bootstrap container.

## Alternatives
- Single privileged principal with API-side checks only: rejected (bypassable via SQL bugs).
- Static S3 keys per engine: rejected (no path scoping, long-lived secrets).
