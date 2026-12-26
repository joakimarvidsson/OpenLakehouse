# 0095. Follow a column through the SQL models

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0012 (lineage), ADR-0068 (what uses a table or column)

## Context
Lineage was recorded per table. To see where a number comes from, people had to open each SQL model on the way.

## Decision
- `GET /catalog/tables/{ns}/{table}/column-lineage?column=` returns the columns that a value is computed from, and those computed from it,
  through all SQL models of all projects, with the SQL expression of each step. `sqlglot`, which the platform already uses, reads the SQL.
- It is worked out from the stored SQL when asked, not recorded in runs. So it is there before a model is built, and it is never older than
  the model.
- Columns that only filter, join or sort are not edges, because they do not make up the value. **Used by** lists them.
- Before the first model the data comes from a pipeline. Pipelines are named with the tables they read, without columns.
- Models whose SQL cannot be read are named in the answer, so a gap is visible.
- The Lineage tab has **Follow a column**, and connected apps get the read tool `column_lineage`. The built-in assistant gets it
  when the conversation speaks of where a value comes from, because each tool makes the choice harder for a small model.

## Consequences
- Python pipelines and notebooks have no column lineage.
- `SELECT *` from a table that is not built yet ends the walk at that table, without the column.
- **Rollback:** revert the change. Nothing is stored.
