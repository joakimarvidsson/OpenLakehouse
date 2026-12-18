# 0026. SQL models: native dbt-style transformations materialized as Iceberg tables

- Status: Accepted
- Date: 2026-12-13
- Refines: ADR-0011 (data quality), ADR-0012 (lineage), ADR-0013 (pipeline plugins), ADR-0014 (catalog access)

## Context
M2 lists a SQL transformation framework ("dbt-core or SQLMesh, ADR pending"). Users need to define derived tables
as SQL, with dependencies, tests and lineage, and rebuild them on demand or on a schedule, the way
teams use dbt or declarative pipeline frameworks. Options considered:

- **dbt-core + dbt-duckdb**: mature, but materializations target DuckDB files or external Parquet; writing Iceberg
  tables through Polaris needs adapter plugins that bypass our catalog permissions and snapshot bookkeeping. Models
  would live in a Git project the control plane does not manage, so RBAC, audit and the run of record would be
  split across two systems. Adds a large dependency tree (Jinja, agate, protobuf, …) to the API image.
- **SQLMesh**: strong semantics (virtual environments, plans), but the same Iceberg write gap, a heavier runtime,
  and its own state store next to the control-plane database.
- **Native models** in the control plane: the subset of dbt most users rely on (SELECT models, `ref()`, a DAG, data
  tests, full-refresh materialization) is small, and every other building block already exists (DuckDB engine on
  the write catalog, pyiceberg writes, quality results, lineage, pipeline runs, schedules, RBAC, audit).

## Decision
1. **Models are control-plane objects** (`sql_models` table): per workspace project, a name, a target namespace
   (default `mdl_<project>`), one DuckDB `SELECT`, a description and data tests. Managed through
   `/api/projects/{project}/models` and the Transforms page. Viewers read; analysts preview with their own read
   access; engineers create, edit, delete and build. Every change is audited.
2. **Templating is limited to `{{ ref('model') }}`**, compiled to `lakehouse.<namespace>.<model>`. Any other
   `{{ … }}` or `{% … %}` is refused, so there is no general template engine to escape. Other tables are referenced
   directly by their qualified name.
3. **Validation at save time**: the whole project graph must compile after every change — unknown refs, cycles,
   self-references, anything other than exactly one `SELECT`, and reserved namespaces (`brz_`, `slv_`, `gld_`,
   `sys`, `olh_`, `main`) are refused with 422. A model cannot be deleted while another model refs it.
4. **Builds are pipeline runs** of the built-in `sql_models` pipeline (`project`, `select`, `dry_run`): the existing
   run history, logs, retries, schedules and backfills apply, and the full profile executes it on Dagster. Models
   build in topological order (ties by name). `select=name` builds a model and its upstream models; `+name` builds it
   and its downstream models.
5. **Test before write**: each model's result is collected as Arrow, its data tests run on it (`not_null`, `unique`,
   `accepted_values`, `min_rows`, `expression`; `warn_only` records a warning), and only then is the table written.
   A failing blocking test fails the run; that model's table and every downstream table stay as they were.
   Results are stored as quality results of the table.
6. **Materialization is a full refresh**: the first build creates the Iceberg table from the result schema (v2,
   merge-on-read defaults); later builds evolve the schema additively (`union_by_name`: new columns added, dropped
   columns kept as nulls) and `overwrite` atomically. Every build is a new snapshot, so earlier builds remain
   readable with time travel and table maintenance (ADR-0021) applies.
7. **Ownership**: a model writes only to a table carrying `olh.model=<project id>/<model>`. A pipeline-owned table or
   another project's model table with the same identifier is never overwritten. Deleting a model or a project keeps
   its tables.
8. **Incremental models** (`materialization: incremental`, optional `unique_key`): the first build and builds with
   `full_refresh` create or replace the table; later builds compile the SQL with its
   `{% if is_incremental() %} … {% endif %}` block kept and `{{ this }}` resolved to the model's own table, so the
   SELECT returns only new rows. The batch is appended, or merged on `unique_key` with pyiceberg `upsert` (matching
   rows updated, others inserted). A batch with duplicate or null keys is refused before anything is written. Data
   tests check the new batch. Exactly this block form is supported (no nesting, no other Jinja).
9. **Lineage**: tables read by the compiled SQL (parsed with sqlglot) become lineage edges to the model table and
   OpenLineage events, like other pipeline steps.

## Consequences
- No new dependency (sqlglot, DuckDB, pyiceberg are already locked).
- Not covered yet: views, snapshots (SCD2), macros, Git-backed model files and import of existing dbt projects.
  Incremental merges rewrite the files that contain matched keys (copy-on-write through pyiceberg `upsert`).
- Models run as the pipeline (writer) identity: an engineer can read any table through a model, which matches the
  engineer role's existing write access. Per-user catalog principals (M6 part 2) would let builds run as the user.
