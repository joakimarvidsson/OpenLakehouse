# 0054. Agents can request schedules and data tests

- Status: Accepted
- Date: 2026-12-18
- Refines: ADR-0052 (MCP write tools as requests the user approves)

## Context
ADR-0052 let connected agents request a pipeline run or table documentation, approved by the person in the
workspace. The next most common changes an agent proposes after investigating data are "run this every morning"
and "guard this model with tests" (often the tests it drafted with the assistant, ADR-0048).

## Decision
Two more request kinds, with the same rules as ADR-0052. They are opt-in, offered only to OAuth-connected people
with `mcp:write` and the engineer role, checked when made, run on approval as the person through the normal route,
and they expire.

- `request_schedule(name, pipeline, cron, timezone, params, reason)`: a new cron schedule. It gets the same checks
  as `POST /api/schedules` (name format and uniqueness, cron and IANA time zone, pipeline parameters). The first run
  time is stored with the request so the person sees when it would start. Approval calls `create_schedule`.
  Table- and file-triggered schedules stay UI-only for now.
- `request_model_tests(project, model, tests, reason)`: data tests to *add* to a SQL model. Each test must parse,
  name one of the model's output columns where it can be known, and be new: duplicates of existing tests are
  dropped, at most 50 per model. Approval re-reads the model, appends the tests that are still new and saves through
  `update_model`, so the model must still compile.
- A read tool `list_models` (viewer) shows models with their project, table, output columns, tests and SQL, so an
  agent can find what to test.
- The Assistant page names each kind in words: the schedule with its cron, time zone and first run, and the tests
  one per line.

## Consequences
- An agent can turn its analysis into an operational change, a schedule or a test, and a person approves it.
- Requests never edit or delete schedules or remove tests. Those stay with people in the UI.

## Alternatives considered
- Letting agents replace a model's whole test list: a request could silently drop tests a person wrote.
- A generic "call this API route" request: the approval screen could not explain it, and every route would become
  reachable by an agent.
