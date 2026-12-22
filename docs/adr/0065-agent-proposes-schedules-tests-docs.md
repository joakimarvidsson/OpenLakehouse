# 0065. The agent proposes schedules, data tests and descriptions

- Status: Accepted
- Date: 2026-12-22
- Refines: ADR-0045 (workspace agent), ADR-0054 (requests for schedules and tests)

## Context
Connected AI tools can request a cron schedule, data tests for a SQL model, and table descriptions. The workspace agent
could not: it told people where to click.

## Decision
- Agents of engineers get `propose_schedule`, `propose_model_tests` and `propose_table_docs`. They only propose.
  The user confirms on the card, and the regular routes make the change with the user's own permissions.
- The checks are those of the MCP requests: pipeline and parameters, cron and time zone, a free schedule name, tests
  that parse and name an output column, columns that exist. Problems go back to the model.
- Only differences are proposed: tests the model already has and unchanged descriptions are left out.
- Two additions to the routes guard against changes made in between:
  - `PUT /projects/{project}/models/{name}` accepts `add_tests`, which adds to the tests the model has at that moment and
    skips those it already has. Approved MCP requests use it too.
  - `PUT /catalog/tables/{ns}/{table}/docs` accepts `expected`, the descriptions the draft was based on, and answers 409
    if one of them has changed.
- Missing or invalid arguments in any drafting tool now go back to the model. Before, they ended the turn with an error.
- Three new eval cases: `schedule`, `add_tests` and `describe_column`, which makes 23.

## Consequences
- The instructions and tools an engineer's local model reads are longer. ADR-0063 reads them ahead of time.
- Changing or removing schedules and tests, and schedules triggered by files or tables, stay manual.

## Alternatives considered
- One generic `propose_change` tool: fewer tokens, but small models fill in specific schemas more reliably.
