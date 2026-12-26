# 0045. Workspace agent: tools as the user, proposals instead of actions

- Status: Accepted
- Date: 2026-12-18
- Refines: ADR-0025 (MCP server), ADR-0030 (workspace assistant), ADR-0044 (model providers)

## Context
M9 asks for an agentic, AI-native workspace. The Ask panel (ADR-0030) turns one question into one SQL suggestion;
people also want to ask follow-up questions, find tables, check pipeline runs and data quality, and be told what to
do next, in one conversation. An agent that can act needs the same guard rails as the people who use it, and must
not become a way around them.

## Decision
- **Assistant page** (`/assistant`, `POST /api/assistant/agent`): a multi-turn chat. The client sends the visible
  history (user and assistant text, at most 40 messages) each turn; the server keeps no conversation state.
- **Tools are the MCP tools** (ADR-0025), filtered by the caller's role and called through `mcp.call_tool`: the same
  argument validation, read-only catalog, SQL guard and audit trail (`mcp.tool`) as an external MCP client. Viewers
  get catalog, lineage, quality, pipeline and run tools; analysts also get `run_sql` and `preview_table`.
- **No actions, only proposals.** `propose_query` returns SQL the user opens in the SQL editor; `propose_pipeline_run`
  (engineers only, known pipelines only) returns a card whose "Approve and start" button calls the ordinary
  `POST /api/pipelines/{name}/runs` with the user's own token. Nothing the agent does changes data or starts work.
- **Rows stay local.** Once a tool has returned table rows, later model calls in that turn skip cloud fallbacks
  (ADR-0044) unless `OLH_ASSISTANT_CLOUD_ROWS=true`; if no local model answers, the turn fails and says why.
- **Bounded**: at most `OLH_ASSISTANT_AGENT_MAX_STEPS` (16; 12 until 1.23.0, 8 until 1.3.0) tool rounds, then the model must answer without tools;
  each tool result is cut to 6,000 characters; the shared concurrency limit (2 model calls) applies. Every turn is
  audited as `assistant.agent` with the step count, proposals, model and provider.
- The bundled Ollama gets a 16,384-token context (`OLLAMA_CONTEXT_LENGTH`, `OLH_ASSISTANT_CONTEXT_LENGTH`): the 4,096
  default does not fit the tool definitions and results.

## Consequences
- With `bonsai-2:9b` on a 4-core CPU the agent found a table, described it, queried it and answered correctly in
  about 2.5 minutes (`apps/api/tests/test_agent_model.py`); larger tiers or a GPU are faster and more reliable.
- Answers are not streamed yet: the page shows a spinner until the turn ends. Streaming, saved conversations,
  write tools behind approval for external MCP clients, and OAuth for MCP are the next M9 steps.
