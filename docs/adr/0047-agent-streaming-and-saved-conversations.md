# 0047. Agent: live steps and saved conversations

- Status: Accepted
- Date: 2026-12-18
- Refines: ADR-0045 (workspace agent)

## Context
On a CPU host a local model takes from tens of seconds to several minutes for one agent turn (ADR-0044 measured
2.5 to 5 minutes for a multi-step answer). A spinner for that long reads as a hang. Conversations also vanished on
reload, so a useful investigation could not be picked up later.

## Decision
- **Live steps**: `POST /api/assistant/agent/stream` runs the same turn as `POST /api/assistant/agent` and answers
  with server-sent events: `step` (tool, arguments, ok) as each tool call finishes, then `turn` (the full result) or
  `error` (`{status, detail}`). Errors found before the turn starts (not configured, busy, bad history, unknown
  conversation) are ordinary HTTP errors. The response disables proxy buffering (`X-Accel-Buffering: no`; the web
  server already proxies `/api/` unbuffered). Tool steps stream; answer tokens do not, because the answer is only
  known to be final once the model stops calling tools, and streaming partial text would mean a second code path for
  every provider for little gain.
- **Saved conversations**: each turn is appended to a conversation owned by the caller (`agent_conversations`:
  owner, title from the first question, messages as JSON with each answer's steps, proposals and model, at most 200
  messages). `conversation_id` continues one; `save: false` keeps a turn off the record. `GET /api/assistant/
  conversations`, `GET .../{id}` and `DELETE .../{id}` see only the caller's own; anyone else's is a 404, the same as
  a missing one. Deletes are audited. Saving uses its own database session, so a streamed turn can finish after the
  request's session has closed.
- **UI**: the Assistant page lists the user's conversations beside the chat, shows the tools in use while a turn
  runs, and reopens a conversation with its tools and proposals.

## Consequences
- Saved answers can contain query results the agent quoted. They stay in the control-plane database, private to
  their owner, which is where saved queries and audit records already live; users can delete them.
- The agent itself stays stateless; the router stores turns. External MCP clients are unaffected.

## Alternatives considered
- WebSockets: rejected; one-way events over a normal authenticated POST are enough and pass the existing proxy.
- Token streaming of the answer: deferred (see above).
