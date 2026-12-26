# 0098. AI columns: a model reads text row by row

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0044 (local model first, rows stay local), ADR-0027 (runs when a table changes), ADR-0086 (restricted schemas)

## Context
Much of what people want to count is inside text: what a review complains about, which city an address names. The assistant answers questions
about such text for a few rows, but its answers do not become data that a query, a metric or a dashboard can use.

## Decision
- A built-in pipeline, `ai_columns`, reads chosen columns of a table with a model and writes the result to a new table with the same key. It
  chooses a label from a list (`classify`), finds values (`extract`) or writes a short text (`write`).
- The source table never changes. A person joins the two tables, or a SQL model does.
- Rows go to the local model only, unless `OLH_ASSISTANT_CLOUD_ROWS` is on, as for every other feature.
- One row per question. That is slower than many rows at once, but a small model does not mix rows up, and one bad answer costs one row.
- The local server is told the shape of the answer as a JSON schema, so a label is always one from the list. The answer is checked all the same,
  asked for once more when it does not fit, and then left empty with the reason in `ai_error`.
- A run reads rows that are new or whose text changed, at most `max_rows`. It saves every 20 rows. A result remembers a hash of the text and of
  the definition, so a changed instruction reads everything again. A new model does not; `redo` does.
- Results of rows that left the source are deleted, so that text about them does not stay behind.
- Before a run, a person sees what the model makes of three rows. That is saved nowhere.
- The pipeline only writes a table that it made from the same source. The result of a restricted schema has to stay in a restricted schema.
- The assistant proposes a run when a user asks in chat (`propose_ai_columns`). The tool is offered only when the user speaks of labels, extracting,
  summaries and the like, as for metrics (ADR-0096).
- It is a pipeline and not a SQL function. A function would run again with every query, for minutes, and hide which model wrote what.

## Consequences
- Schedules, table triggers, retries, lineage and approval of requests from the assistant and connected apps work as for every pipeline.
- A small model on a CPU needs seconds per row. Thousands of rows take hours, spread over runs, or a GPU.
- The model can be wrong. The result table says so in its description, and names the model for each row.
- Text in a row can try to give instructions. The model has no tools here and its answer is only stored, so the worst case is a wrong value.
- **Rollback:** revert the change. Result tables stay as ordinary Iceberg tables; drop them if they are not wanted. There is no migration.
