# 0092. Build what a change touched

- Status: Accepted
- Date: 2026-12-26
- Refines: ADR-0026 (SQL models), ADR-0060, ADR-0061, ADR-0074 and ADR-0090 (drafted and requested models)

## Context
Creating or changing a SQL model does not change its table. After approving a change, a person had to open Transforms and build the
whole project, or remember to do it later. A connected agent did not learn that anything was left to do.

## Decision
- After a drafted or requested model is saved, the page offers **Build now**. It builds the models that changed and the models downstream
  of them, not the rest of the project.
- `select` of the `sql_models` pipeline and of `POST /projects/{p}/models/build` takes several names, separated by spaces. Each one keeps
  its meaning: `name` is the model with its upstream models, `+name` the model with its downstream models.
- `get_request` tells the agent, for an approved change, which pipeline run builds it. The agent requests that run like any other.
- Nothing is built without a click: a build writes tables and can be expensive.

## Consequences
- A model whose upstream models were never built fails with the name of the missing table. Build the project once.
- **Rollback:** a build commits a snapshot, so a table can go back to the one before.
