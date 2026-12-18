# 0025. MCP server: read-only lakehouse tools for AI assistants

- Status: Accepted
- Date: 2026-12-04
- Refines: ADR-0014 (catalog-enforced access), ADR-0024 (API tokens)

## Context
M7 asks for agent access through the Model Context Protocol, read-only by default, with permission-scoped tools and
writes enforced by the backend. Assistants run outside the platform (Claude Code, Claude Desktop, IDEs, custom
agents) and need a stable credential that is not a person's password.

## Decision
1. **Transport.** MCP Streamable HTTP at `POST /api/mcp` inside the API process, behind the existing TLS front door.
   Responses are `application/json`; the server never opens an SSE stream (`GET` → 405), and it is stateless (no
   `Mcp-Session-Id`). Protocol versions 2025-11-25, 2025-06-18 and 2025-03-26 are accepted (2026-07-28 added by ADR-0053); JSON-RPC batches are
   answered for 2025-03-26 clients. Implemented directly (about 400 lines) instead of adding the MCP SDK and its
   dependency tree to the API image; compatibility is checked against the official Python SDK client.
2. **Authentication.** A bearer token on every request, validated by the same code as the REST API. API tokens from
   service accounts (ADR-0024) are the intended credential: revocable, expiring, role-capped. Missing or invalid
   tokens get 401 with `WWW-Authenticate: Bearer`. OAuth for MCP is deferred to the OIDC work (M6 part 2).
3. **Authorization.** Each tool has a minimum role; `tools/list` is filtered by it and `tools/call` re-checks it.
   SQL tools need analyst, metadata tools viewer.
4. **Read-only, enforced below the tool layer.** All catalog and SQL access uses the reader principal and the
   read-only SQL guard, even for engineer and admin tokens. A write would be refused by Polaris itself
   (ADR-0014), not only by the guard. No write tools exist; adding one needs a new ADR.
5. **Audit.** Every call is recorded (`mcp.tool`, outcome allowed/denied/failed); rejected SQL also as `mcp.sql`;
   SQL lands in the query history.
6. **Browser isolation.** Requests with an `Origin` header are refused unless the origin is listed in
   `OLH_MCP_ALLOWED_ORIGINS` (DNS-rebinding protection; the Host header is not trusted for this).
7. **Switch.** `OLH_MCP_ENABLED` (default on, because the tools are read-only and token-gated).

## Consequences
- Any MCP client can explore and query the lakehouse with a scoped, revocable token.
- Query results flow to whatever model the client uses; docs/mcp.md says so.
- No write tools, no resources/prompts yet, no OAuth discovery; clients configure the bearer header themselves.
- Tests: `apps/api/tests/test_mcp.py` (protocol, roles, read-only, audit, auth, origin), `tests/e2e/test_13_mcp.py`
  (handshake with an API token, Gold query, writes refused for an engineer token with the table unchanged,
  revocation).
