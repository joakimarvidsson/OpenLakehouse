# 0061. The agent proposes edits to SQL models as a diff

- Status: Accepted
- Date: 2026-12-22
- Refines: ADR-0058 (drafted SQL models)

## Context
After "draft me a model" comes "now leave out cancelled orders". The agent could only draft a new model. Rewriting an
existing one is riskier: a model can drop a column nobody mentioned, or overwrite a change that a colleague made
while the draft was on screen.

## Decision
- Engineers' agents get `propose_model_edit(project, name, sql, summary)` with the complete new SQL. It changes
  nothing. The turn returns a card with a line diff and an **Apply change** button.
- The edit is checked against the project's other models with the rules of the update route (one SELECT, known refs,
  no cycles). An incremental model must keep its unique key columns.
- The card says which columns the edit removes and how many data tests on them will fail. This is a warning, not a
  refusal, because removing a column can be what the user asked for.
- Applying sends the SQL that the draft was based on (`expected_sql`). `PUT /projects/{project}/models/{name}` answers
  409 when the model has changed since, so nobody's work is overwritten. The field is optional for other clients.
- `list_models` takes an optional `model`, and returns the materialization, the unique key and whether the SQL was cut
  at 4,000 characters. Models longer than that are refused, because the agent has not seen all of the SQL.
- New eval case `edit_model`: only the asked filter is added and every column is kept.

## Consequences
- The table changes at the project's next build, not when the edit is applied.
- Renaming a model or changing its tests or materialization stays manual.
