# 0058. The agent drafts SQL models that an engineer creates

- Status: Accepted
- Date: 2026-12-18
- Refines: ADR-0045 (workspace agent), ADR-0054 (`list_models`)

## Context
"Build me a table of revenue per customer" is the most common request after a question about data. The agent could
already write the SELECT, but the user had to copy it into Transforms, pick a name and fix whatever the create
route rejected. Letting the agent create models itself would let a model (or an instruction injected into
metadata) change what the platform builds.

## Decision
- Engineers' agents get a `propose_model(project, name, sql, description)` tool. It creates nothing. The turn returns
  a "New SQL model" card with the SQL, and the model is created only when the engineer clicks **Create model**,
  which calls the regular `POST /api/projects/{project}/models` with the engineer's own session.
- The draft is checked before it is proposed, with the same rules as the create route: the project exists, the name
  is valid and unused, `{{ ref() }}`s name existing models, and the SQL is exactly one SELECT. Problems go back to
  the model as tool errors so it can fix the draft in the same turn.
- The check reads the project through the MCP `list_models` tool, which now also lists project names. It therefore
  runs with the caller's role, is audited, and is replaced by a fake in evaluations.
- The system prompt asks the agent to test the SELECT with `run_sql` first.
- New eval case `draft_model`: the proposed SQL must run on the evaluation lake and give one row per customer
  (ann at 14.5).

## Consequences
- Analysts and viewers never get the tool; their agents can still propose a query.
- The model is built by the project's next build; the card links to Transforms.
- Drafting dashboards from a question is the next step, with the same propose-then-confirm shape.
