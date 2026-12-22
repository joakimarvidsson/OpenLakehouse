# 0074. Connected apps request edits to SQL models

- Status: Accepted
- Date: 2026-12-22
- Refines: ADR-0060 (apps request models and dashboards), ADR-0061 (edits as a diff)

## Context
An AI tool connected over MCP could request a new SQL model or data tests, but not a change to a model that exists. A coding agent
that found out why a build failed could only describe the fix.

## Decision
- New MCP write tool `request_model_edit` (engineers, scope `mcp:write`): the complete new SQL of an existing model, with a reason.
- It passes the same check as the assistant's own proposals: the model graph, the engine's plan (ADR-0073), and what the edit removes
  or breaks (ADR-0068).
- The request shows the same diff and warnings on the Assistant page as a proposal of the assistant. Approving it changes the model
  as the person who approves. It fails if the model was changed after the request was made.
- "Always allow" rules (ADR-0056) stay limited to pipeline runs, so every edit is seen by a person.

## Consequences
- Only the SQL can be changed this way, not the name, namespace or materialization.
