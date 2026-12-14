# 0034. Dev/test/prod catalog environments and table promotion

- Status: Accepted
- Date: 2026-12-14
- Refines: ADR-0003 (Polaris catalog), ADR-0017 (execution backends)

## Context
M2 lists dev/test/prod catalogs. Until now every pipeline, SQL query and notebook wrote to one Polaris catalog.
Trying a pipeline change, a new connector or different parameters therefore meant writing into the tables that
dashboards, models and other pipelines read. Databricks users separate this with one Unity Catalog per
environment and promote data or code between them.

## Decision
1. **One Polaris catalog per environment.** `prod` is the existing catalog (`OLH_CATALOG`, default `lakehouse`).
   `OLH_CATALOG_ENVIRONMENTS` (default `dev,test`) adds catalogs named `<catalog>_<env>` with warehouses under
   `s3://<bucket>/warehouse/<catalog>_<env>`. Bootstrap creates them and gives each the same catalog roles and
   grants as prod (writer and reader principals), so access control is enforced by Polaris in every environment.
   Environment names are lowercase letters and digits; `prod` cannot be redefined.
2. **The environment is chosen per action, prod by default.** Pipeline runs, schedules and backfills carry an
   `environment` column (migration `f3c5e7a9b1d4`); the step context opens the catalog and DuckDB attachment of
   that environment, so plugins need no change. The SQL editor (`/api/sql/execute`, export, schema) and every
   Data Explorer route take `environment`. Unknown environments are refused (422). Only DuckDB attaches
   non-prod catalogs; Trino and Spark serve prod only (400), because their catalogs are static server config.
3. **Records stay apart.** Lineage edges, data-quality results and maintenance records of a non-prod table use
   the name `<env>:ns.table`, so a dev run never shows up in prod lineage or quality history. Table-change
   triggers key watched tables the same way. OpenLineage events use the namespace `polaris://<catalog>_<env>`.
4. **Promotion copies a snapshot.** `POST /api/catalog/promote` copies the current snapshot of a table from one
   environment to another: the target table is created with the source schema, partition spec, sort order and
   properties, or, if it exists, its schema is widened (union by name) and its contents replaced in one Iceberg
   commit (overwrite). The previous target snapshot stays readable by time travel. The table property
   `olh.promoted_from` (`<env>:ns.table@<snapshot>`) and `olh.promoted_by` record where the data came from; a
   lineage edge `catalog.promote` links source and target. Engineers can promote into dev/test; only admins can
   promote into prod. Every promotion, allowed or denied, is audited.
5. **The web app has a global environment switcher** (top bar, remembered per browser, hidden when only prod
   exists) for the Data Explorer, SQL editor and search; non-prod is shown in amber. Run and schedule forms
   have their own environment field, defaulting to the switcher. Runs and schedules show a chip when not prod.

## Alternatives considered
- **Namespaces per environment in one catalog** (`dev_slv_markets`): no Polaris change, but pipelines hard-code
  their namespaces, grants would need per-namespace roles, and a mistake writes straight into prod.
- **Promotion by registering the source data files** (`add_files`) instead of copying: no data copy, but the
  target would point at files under the source warehouse, where dev maintenance (orphan cleanup, snapshot
  expiry) could delete them. Copying keeps each environment self-contained.
- **Branches/tags inside one table (Iceberg WAP)**: elegant for single tables, but pipelines write many tables and
  DuckDB/PyIceberg branch support for writes is incomplete.

## Consequences
- Promotion reads the whole snapshot into memory on the API; it is meant for curated tables, not terabytes. A
  streaming or file-level promotion can replace it later behind the same endpoint.
- Notebooks, dashboards, MCP, feature views and model pipelines still read prod; they can adopt the
  `environment` parameter later.
- Backups include all environments (same Polaris database and bucket).
