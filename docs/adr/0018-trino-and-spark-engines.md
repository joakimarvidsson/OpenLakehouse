# 0018. Trino and Spark on the same Polaris tables: catalogs, principals, guard rules

- Status: Accepted
- Date: 2026-10-11
- Refines: ADR-0005 (DuckDB + Trino, Spark), ADR-0010 (profiles), ADR-0014 (catalog-enforced access)

## Context
M3 adds Trino 483 and Spark 4.1 to the full profile. Both must work on the tables the platform
already writes (Iceberg v2 in Polaris on RustFS), and the security model of ADR-0014 must still hold:
analysts and viewers cannot write, whatever engine they use, and the enforcement point is the catalog
(Polaris) and its vended storage credentials, not the UI or an engine's own ACL.

Constraints found while building it:
- Trino accepts passwords only over HTTPS (`Password not allowed for insecure authentication`, even
  with `allow-insecure-over-http=true`), so password users need TLS on the coordinator.
- Trino catalogs are global. A user cannot be given "the same catalog name, but with other
  credentials", so a reader and a writer view of one Polaris catalog are two Trino catalogs.
- Spark Connect 4.1 supports a pre-shared bearer token (`SPARK_CONNECT_AUTHENTICATE_TOKEN`); the stock
  Python client only sends it over TLS (or to localhost).
- Polaris refuses `DROP TABLE ... PURGE` unless `polaris.config.drop-with-purge.enabled` is set; Trino
  always requests purge.

## Decision
1. **Two Trino catalogs on one Polaris catalog** (not one catalog + Trino ACL, which would make Trino the
   enforcement point):
   - `lakehouse` authenticates to Polaris as `olh_trino_reader` (principal role `olh_readers`);
   - `lakehouse_rw` authenticates as `olh_trino_writer` (principal role `olh_writers`).
   Both use OAuth2 client credentials and `vended-credentials-enabled=true`; data files are read and
   written with Polaris-vended, path-scoped STS credentials from RustFS (no static S3 keys in Trino).
   A write sent to `lakehouse` fails in Polaris (metadata commits, creates, drops) or in storage (data
   files, read-only vended credentials), even when Trino's own access control allows it.
2. **Engine principals per engine**: `olh_trino_reader/writer` and `olh_spark_reader/writer` are created
   by the API's idempotent bootstrap in the same principal roles as the control plane's principals, so
   grants stay in one place while each engine's credentials can be rotated or revoked on its own
   (`openlakehouse-api rotate-catalog-credentials` rotates them too).
3. **Secrets are rendered, never baked.** Principal secrets live Fernet-encrypted in the control-plane
   DB. At start the API writes them into one volume per engine (`trino-secrets`, `spark-secrets`, mounted
   only into the API and that engine): Trino gets `catalog.env` (Polaris credentials, internal shared
   secret), `password.db` (PBKDF2 hashes of its two service users) and a self-signed TLS key/certificate;
   Spark gets `catalog.env`. Container entrypoints read them at start (`${ENV:...}` substitution in Trino
   catalog files; a rendered `spark-defaults.conf` in Spark). Service-user passwords and the Spark Connect
   token come from `.env` (`./olh init`, or appended by `./olh up --profile full`).
4. **Trino users and access control.** Password-file users `olh_ro` (analysts; `lakehouse` read-only)
   and `olh_rw` (engineers/admins; `lakehouse` and `lakehouse_rw`). File-based access control denies every
   other catalog (incl. `system`), all procedures and all session properties except
   `query_max_run_time` (set by the API per query). Only the two catalog files are mounted, so `tpch`,
   `jmx`, `memory`, … do not exist. HTTPS on 8443 with the API verifying the rendered certificate; plain
   HTTP stays on for the coordinator's own discovery/health and refuses unauthenticated requests.
5. **SQL service.** `POST /api/sql/execute` takes `engine: duckdb|trino`. The Trino guard (sqlglot
   parse + token checks) mirrors the DuckDB rules: one statement; reads (SELECT/WITH/VALUES, DESCRIBE,
   SHOW, EXPLAIN of an allowed statement) for analysts; CREATE TABLE [AS]/SCHEMA, INSERT, UPDATE, DELETE,
   MERGE, DROP TABLE/SCHEMA, ALTER TABLE for engineers, only into the lakehouse catalog; no SET/RESET
   SESSION, USE, transactions, CALL, PREPARE/EXECUTE, GRANT, views/functions, table functions, `system.*`,
   other catalogs, or explicit table `location`s. Engineers write `lakehouse.<ns>.<table>` as in DuckDB;
   the API rewrites those catalog tokens to `lakehouse_rw` (byte-for-byte otherwise) and connects as
   `olh_rw`; analysts connect as `olh_ro` and may not name `lakehouse_rw`. Query history, audit (with an
   `[engine]` prefix), cancellation (`DELETE` on the running query) and timeouts work for both engines;
   results have the same JSON shape.
6. **Spark** is one image (`openlakehouse/spark`: `apache/spark:4.1.3-scala2.13-java21-python3-ubuntu`
   + `iceberg-spark-runtime-4.1_2.13:1.12.0` + `iceberg-aws-bundle:1.12.0`, jars verified against
   Maven Central SHA-512 at build time, nothing downloaded at runtime). It runs as a long-lived Spark
   Connect server (`sc://spark:15002`, platform network only, bearer token required, refuses to start
   without one) and, via `./olh spark-submit APP`, as a one-off batch job container with the same
   configuration. Catalogs `lakehouse` (reader) and `lakehouse_rw` (writer, with ADR-0002 table
   defaults: v2, merge-on-read, zstd), S3FileIO with vended credentials, metadata caching off so commits
   by other engines are seen immediately. Anyone holding the Connect token can run code in the Spark
   JVM and use `lakehouse_rw`: it is an engineer-level credential.
7. **Proof.** `tests/e2e/test_07_engines.py` (full profile): Trino and DuckDB agree on Gold aggregates;
   Spark writes (create, append, schema evolution) → DuckDB and Trino read identical rows; Trino CTAS +
   INSERT → Spark and DuckDB read them; DuckDB + PyIceberg writes → Spark and Trino read them; time travel
   by snapshot id agrees in DuckDB, Trino and Spark; writes through the read-only catalogs of Trino and
   Spark are rejected by Polaris/vended credentials; Trino ACL, Spark Connect token, and the API guard
   (viewer, analyst writes, `lakehouse_rw`, `system`, session/procedure statements) hold; Trino
   cancellation through the API.

## Consequences
- Full profile memory grows by about 2 GB (Trino heap capped at 2 GiB, Spark driver 1 GiB; measured in
  docs/operations.md). Lite is unchanged except two empty secret volumes mounted into the API.
- `DROP TABLE` through Trino fails (Polaris purge disabled); drop through DuckDB/Spark without purge.
  Enabling purge is a separate decision (it deletes files immediately and interacts with backups).
- Trino's catalog/storage errors are generic for some operations ("Failed to create transaction");
  Polaris logs the exact denial. ALTER TABLE commits surface Polaris' own "Forbidden: Principal ..." text.
- Trino's self-signed certificate is trusted by the API through the secrets volume; external clients
  must pin it (`docker compose cp` or trust on first use) until TLS termination with a real CA (M6).
- The Trino service users are shared by all users of a role; per-user identity in Trino arrives with
  OIDC (M6). The API records the platform user as a client tag (`olh_user:<name>`) on each Trino query.
- SQL export (CSV/Parquet) still runs on DuckDB only.
- Spark is not yet wired to notebooks or the UI (next M3 steps); the Connect server is the integration point.

## Alternatives
- **One Trino catalog + Trino file ACL read-only for analysts**: Trino would be the only thing
  preventing writes with a writer principal. Rejected (ADR-0014).
- **Trino `iceberg.security=read_only` on `lakehouse`**: would hide Polaris' enforcement behind Trino's
  and is redundant with the reader principal; not used, so tests can prove Polaris rejects the writes.
- **Plain HTTP + trusted `X-Trino-User` header**: anyone on the network could impersonate `olh_rw`. Rejected.
- **Spark as a job-only container** (no Connect server): enough for batch, but tests and notebooks would
  need Docker access to start jobs. The image supports both; the server is used because RAM allows it.
- **Shared engine principals with the API (`olh_reader`/`olh_writer`)**: fewer principals, but rotating the
  API's secrets would break running engines and Polaris could not tell engines apart. Rejected.
