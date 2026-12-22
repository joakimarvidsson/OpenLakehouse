# 0060. Connected AI tools can request SQL models and dashboards

- Status: Accepted
- Date: 2026-12-22
- Refines: ADR-0052 (write tools are approval requests), ADR-0054 (more request kinds), ADR-0058, ADR-0059

## Context
The workspace agent can draft SQL models and dashboards. People who work in another AI tool, connected over MCP, had
to copy the SQL into the workspace by hand.

## Decision
- Two more write tools, under the same conditions as the others (`OLH_MCP_WRITE_TOOLS=true`, an OAuth connection with
  `mcp:write`, engineer role): `request_sql_model` and `request_dashboard`.
- Both use the checks of the workspace agent's drafts, now in one module, `drafts.py`. A dashboard's queries are run
  read-only as the person, and only column names decide the result.
- The approval card shows the full SQL. Approving creates the model or dashboard through the regular route as the
  person. If something changed in between, such as the name being taken, the request fails with the reason.
- "Always allow" rules (ADR-0056) still cover pipeline runs only.

## Consequences
- An analyst can create dashboards directly but cannot request them from another tool, because approving any request
  needs the engineer role. One rule for all requests is easier to reason about.
