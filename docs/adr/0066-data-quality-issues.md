# 0066. Data quality issues across all tables

- Status: Accepted
- Date: 2026-12-22
- Refines: ADR-0045 (workspace agent)

## Context
Every check a pipeline or SQL model runs is recorded, but results were shown one table at a time. Nobody, and no agent,
could answer "is anything wrong with our data?" without opening every table.

## Decision
- `GET /catalog/quality-issues` lists the checks whose latest result did not pass: failures first, then warnings,
  newest first, with observed and expected values, since when, and the run and pipeline that recorded it.
- The latest result decides, so an issue disappears when the check passes again. `since` is the first result after the
  check last passed.
- Left out: tables that were dropped or that the caller cannot see, other environments, and checks that have not run for
  30 days (`days` changes this). At most 100 issues are returned.
- The MCP tool `list_quality_issues` returns the same for viewers and above, and the workspace agent uses it.
- The home page has a Data quality card. Each issue links to its table and to a prepared question for the assistant.
- New eval case `quality`, which makes 24.

## Consequences
- A check that was removed from a pipeline stays listed for up to 30 days, until it ages out.
- Observed values can come from the data, as in the existing table quality results that viewers already see.
