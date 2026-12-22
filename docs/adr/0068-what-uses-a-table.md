# 0068. What uses a table or column

- Status: Accepted
- Date: 2026-12-22
- Refines: ADR-0045 (workspace agent), ADR-0061 (the agent edits SQL models)

## Context
Lineage shows which pipelines read and wrote a table when they last ran. It does not know about dashboards or saved
queries, or about a model that has not been built yet, and it does not go down to columns. So neither a person nor an
agent could answer "what breaks if I remove this column?", and an agent's edit of a SQL model only warned about the
model's own data tests.

## Decision
- `GET /catalog/tables/{ns}/{table}/usage` lists the SQL models, dashboard widgets, saved queries and pipelines that read
  a table directly, with the columns each one uses. `column` limits it to what uses that column or may use it.
- Models, widgets and saved queries are read from their stored SQL (sqlglot), so a use shows before anything has run.
  Pipelines come from recorded lineage, without columns.
- Column use errs on reporting too much. `columns` is null for `SELECT *`, `COLUMNS(...)`, pivots, natural joins, whole
  rows and SQL that cannot be read. An unqualified name in a join counts if the table has such a column.
- Saved queries are listed only for analysts and above, who can already read them.
- The MCP tool `table_usage` returns the same, and the workspace agent must call it before it says what a change breaks.
- A proposed model edit that removes columns shows what uses them. It is a warning; the user still decides.
- The Lineage tab of a table has a "Used by" card. New eval case `usage`, which makes 25.

## Consequences
- Only direct uses are listed. A model's own table is part of the answer, so the next step can be looked up the same way.
- Notebooks, MCP clients and tools outside the workspace that query a table are not known.
- Dashboards and models refer to production tables, so other environments have no usage list.
