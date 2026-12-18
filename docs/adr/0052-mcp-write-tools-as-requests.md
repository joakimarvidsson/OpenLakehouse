# 0052. MCP write tools as requests the user approves

- Status: Accepted
- Date: 2026-12-18
- Refines: ADR-0025 (MCP server), ADR-0045 (workspace agent proposals), ADR-0051 (OAuth for MCP clients)

## Context
External agents connected through MCP could only read. Useful agent work often ends in a change: refresh a stale
pipeline, write the descriptions it drafted. Letting an agent change things directly would put every change behind
a model's judgement and a token that may leak. The workspace agent already solves this with proposals the user
approves (ADR-0045); external agents need the same step, but the person is not in the agent's UI.

## Decision
Opt-in (`OLH_MCP_WRITE_TOOLS=true`, off by default) write tools that only *file a request*:

- `request_pipeline_run(pipeline, params, reason)` and `request_table_docs(namespace, table, comment, columns,
  reason)` (engineer role), and `get_request(request_id)` to follow up. The request is checked when made (pipeline
  and parameters resolve; table and columns exist) and stored as pending (`action_requests`, migration
  `e3a5c7e9b1d4`). Annotations say the tools are not read-only.
- They are offered only to people connected with OAuth (ADR-0051), who are the approvers. API tokens (service
  accounts), session tokens on `/api/mcp` and the workspace agent never see them.
- They need the OAuth scope `mcp:write`, advertised in the authorization server metadata only when enabled and
  shown on the consent page. Without it, a call gets HTTP 403 with `error="insufficient_scope", scope="mcp mcp:write"`
  so the client can step up (MCP authorization, scope challenge handling).
- The person sees pending requests on the Assistant page ("Requests from connected apps") with the app's name and
  reason, and approves or rejects them there (`GET /api/actions`, `POST /api/actions/{id}/approve|reject`, session
  tokens only, own requests only). Approval runs the normal route (`POST /pipelines/{name}/runs`,
  `PUT /catalog/tables/{ns}/{table}/docs`) as that person with their current role (engineer), so its checks and
  audit apply. Requests expire after 24 hours (`OLH_MCP_REQUEST_TTL_HOURS`); at most 20 wait per person.

## Consequences
- An agent can do the legwork and hand over a ready change; a person decides, in the workspace, every time.
- A leaked `mcp:write` token can only create pending requests, which expire, and the user sees them.
- New kinds of change (schedules, data tests) can be added as request kinds, each with its own check and route.
- Approval is per request; there is no "always allow" yet.

## Alternatives considered
- Direct write tools gated by role: one prompt injection away from changing production data.
- Approval inside the MCP client (elicitation): depends on each client's UI and would trust the client to show the
  real change; approval in the workspace shows what the server will run.
