# 0003. Apache Polaris as the Iceberg REST catalog

- Status: Accepted
- Date: 2026-10-11

## Context
The catalog is the governance and interoperability hub. We need the following:
- a full Iceberg REST spec implementation
- RBAC
- external OIDC (Keycloak)
- credential vending or another way for engines to reach storage
- Postgres persistence
- S3-compatible storage support
- vendor-neutral governance

See [component-matrix §2](../research/component-matrix.md#2-catalog).

## Decision
Use **Apache Polaris 1.8.0** (`apache/polaris:1.8.0`, Apache-2.0, released 2026-09-28) with these settings:
- JDBC persistence on `postgres:17.11`.
- `polaris.authentication.type=external` (or `mixed` during bootstrap), with Keycloak as the OIDC tenant (ADR-0009).
- One catalog per environment (`lakehouse`), backed by RustFS: `storageType S3`, `pathStyleAccess true`, `endpointInternal`. This follows the upstream `site/content/guides/rustfs` Compose guide.
- The control plane manages principals, roles and grants through the Polaris Management API.

## Consequences
- Every engine connects the same way:
  - DuckDB: `ATTACH ... TYPE ICEBERG`, OAuth2 client credentials, documented Polaris page.
  - Trino: `iceberg.rest-catalog.security=OAUTH2`.
  - Spark: `org.apache.iceberg.rest.RESTCatalog`.
  - pyiceberg: REST.
- **Risks:**
  1. Credential vending with RustFS (STS) is unverified. The fallback is static per-engine S3 keys and `--no-sts` (CLI support added in 1.8.0). This needs a spike.
  2. In external auth mode, Polaris principals and roles must already exist and their names must match the Keycloak token claims. The control plane must synchronise them.
  3. JVM footprint is roughly 0.5–1 GB.
- Upside: an ASF top-level project (graduated Feb 2026), monthly releases, OPA/Ranger authz extensions, an OpenLineage extension, and Generic Tables for non-Iceberg assets.

## Alternatives
| Option | Why not (now) |
|---|---|
| **Lakekeeper** 0.13.6 (Apache-2.0, Rust) | Very attractive operationally: a single small binary, OpenFGA, OIDC, and documented with DuckDB. But it is pre-1.0, governed by a single company (Vakamo), and some features are only in Lakekeeper+. **Kept as the documented fallback.** We avoid Polaris-only APIs in data paths so that a swap is mostly a configuration change. |
| **Apache Gravitino** 1.3.1 | A federation and metadata lake: broader scope, heavier, and its IRC is a separate server. Revisit if multi-catalog federation is needed. |
| **Unity Catalog OSS** 0.6.0 | Delta-first. Iceberg REST write support in OSS is unverified or limited. It would also split governance between Delta and Iceberg. |
| **Nessie** | Momentum has moved to Polaris. Git-style branching is not required for v1. |
