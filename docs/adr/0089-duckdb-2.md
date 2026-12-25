# 0089. DuckDB 2.0 with the SQL meaning of 1.5

- Status: Accepted
- Date: 2026-12-25
- Refines: ADR-0014 (access enforced by the catalog), ADR-0026 (SQL models)

## Context
DuckDB runs the SQL editor, dashboards, SQL models and most pipelines. Version 2.0 (2026-10-21, now 2.0.1) is the new long-term release;
1.5 is supported until March 2027. It changes what some SQL means: `x // 0` and `x % 0` are errors instead of NULL, `~` matches a part
of the text instead of all of it, and the lambda `x -> x + 1` is refused. Models and dashboards that users saved would break or, for
`~`, silently give other results. It also adds table functions that change the engine from within a `SELECT`.

## Decision
- Upgrade to 2.0.1, in the API and in notebooks.
- Every engine that runs SQL written by users keeps the three meanings of 1.5 with DuckDB's own settings. They stay for all 1.x versions
  of OpenLakehouse.
- The SQL service refuses the functions that register external resources or change the grammar, logging or profiling. In 2.0 the
  locked configuration stops most of these too; in 1.5 it did not stop `enable_logging`.
- Notebooks use plain DuckDB, so they follow its defaults.

## Consequences
- A `MERGE` whose source has two rows for one target row is now an error. There is no setting for this, and the result was arbitrary.
- DuckDB 2.1 removes the setting for the old lambda. Before that upgrade, saved SQL must be rewritten or the change left to version 2.0
  of OpenLakehouse.
- DuckDB files are not used for storage, so its new file format has no effect here. Tables are Iceberg tables.
- **Rollback:** revert the change or run the release before. No data was converted.

## Alternatives
- Follow the new defaults at once: a silent change of results in a minor version of OpenLakehouse is not acceptable.
- Stay on 1.5 until March 2027: no benefit, all tests pass on 2.0.1.
