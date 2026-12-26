# 0094. Change the columns of a table, and go back

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0003 (catalog), ADR-0052 (requests from connected apps), ADR-0068 (what uses a column)

## Context
Columns could only be added, by a pipeline or a model. Renaming or dropping one needed `ALTER TABLE` in the SQL editor, which does not say
what breaks and has no way back.

## Decision
- The Schema tab of a table lets engineers add, rename, widen (int to long, float to double, decimals with more digits) and drop columns.
  All changes of one save are one Iceberg commit. No data file is written.
- Before the change, the page lists the SQL models, dashboards, saved queries and pipelines that read a renamed or dropped column, and the
  pipelines that write the table. The API refuses the change when something uses such a column, unless the caller sets `accept_uses`.
- A change names the `schema_id` it was based on and is refused when the columns changed since.
- **Going back** makes an earlier Iceberg schema current again. A dropped column stays in the data files, so its values return. Going back
  is refused when values were written that do not fit in the earlier type, or rows without a column that was required.
- A table that a SQL model builds is refused: its columns come from the SQL. So are drops of columns that partition or sort the table.
- Connected apps get `request_column_changes`. The person approves it with the same list in view. When something else started to use the
  columns since the request, the approval fails and says so.

## Consequences
- Values of a dropped column are gone for rows that are rewritten later, by compaction or an overwrite. The way back is for mistakes, not
  an archive. It is also not a way to erase data: use a rewrite and snapshot expiry for that.
- Stored SQL is not rewritten when a column is renamed.
- Nested columns are not changed here.
- **Rollback:** revert the change. Tables keep working, since these are ordinary Iceberg schemas.
