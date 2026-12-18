# 0051. OAuth 2.1 sign-in for MCP clients

- Status: Accepted
- Date: 2026-12-18
- Refines: ADR-0025 (MCP server), ADR-0024 (API tokens), ADR-0039 (sign out everywhere)

## Context
Until now an AI tool reached `/api/mcp` with an API token that an engineer created and pasted into the tool's
config. That is fine for automation but wrong for people: the token is long-lived, belongs to a service account
rather than the person, needs an engineer, and ends up in plain-text config files. The MCP authorization
specification (revision 2026-07-28) defines OAuth 2.1 for HTTP servers: Protected Resource Metadata (RFC 9728),
authorization server discovery (RFC 8414), PKCE, resource indicators (RFC 8707), and Client ID Metadata Documents
as the preferred way for clients to identify themselves, with Dynamic Client Registration (RFC 7591) deprecated but
still used by older clients. Current clients (Claude Code, Cursor, VS Code and others) implement it, so adding the
server is one URL and a browser sign-in.

## Decision
The workspace is its own authorization server for the MCP resource (`openlakehouse.oauth`,
`routers/oauth.py`, consent page `/oauth/authorize`):

- A 401 from `/api/mcp` carries `WWW-Authenticate: Bearer resource_metadata=".../.well-known/oauth-protected-resource/api/mcp", scope="mcp"`.
  The metadata documents are served at the origin root (nginx routes exactly those two paths to the API).
- Issuer and resource come from `OLH_PUBLIC_URL`, or from the request's scheme and host (`X-Forwarded-Host` set by
  nginx). Tokens are bound to that resource (`aud`) and refused for any other.
- Clients: Client ID Metadata Documents (fetched over HTTPS, `client_id` must equal the URL, at most 10 KB, cached
  per `Cache-Control` for 1 to 60 minutes, private and link-local addresses refused, optional host allow-list
  `OLH_MCP_OAUTH_CLIENT_HOSTS`) and Dynamic Client Registration (`OLH_MCP_OAUTH_REGISTRATION_ENABLED`, on by
  default, capped at 1000 clients). Public clients only: PKCE S256 is required; redirect URIs match exactly, except
  loopback HTTP redirects, whose port may vary (RFC 8252).
- Consent: a signed-in person (session token; not API or notebook tokens) sees the client's name, whether it is
  verified (metadata document host) or self-registered, and where the browser will go, then allows or denies.
  Errors about the client or redirect URI are shown, never redirected. Responses carry `iss` (RFC 9207).
- Tokens: 1-hour JWT access tokens of type `mcp` that name their grant; 30-day refresh tokens that rotate on every
  use, stored as SHA-256 only. A replayed refresh token or a reused authorization code revokes the grant.
  `/api/mcp` re-checks the grant, the user's state and session epoch, and the user's current role on every request;
  the rest of the API refuses `mcp` tokens.
- Users list and disconnect their apps in Settings, Connected apps (`GET/DELETE /api/oauth/grants`); clients can
  revoke with RFC 7009 (`/api/oauth/revoke`). Sign out everywhere ends all grants. Everything is audited
  (`oauth.authorize`, `oauth.token`, `oauth.register`, `oauth.revoke`).
- API tokens and session tokens keep working on `/api/mcp`; `OLH_MCP_OAUTH_ENABLED=false` turns OAuth off.

## Consequences
- Connecting a tool is `claude mcp add --transport http openlakehouse https://<host>/api/mcp` and a click on Allow;
  the tool acts as that person with that person's role, and the audit log shows the person.
- Single sign-on users get it for free: the consent page uses the normal workspace sign-in (ADR-0032).
- The CIMD fetch checks addresses before connecting, but DNS could change between the check and the request
  (rebinding); the document is size-capped, never followed through redirects, and only read for a name and redirect
  URIs, which limits the effect. Sites that need more set `OLH_MCP_OAUTH_CLIENT_HOSTS`.
- A self-registered client's name is not verified; the consent page says so.
- Browser-based MCP clients on another origin are not supported (no CORS on the token endpoint).

## Alternatives considered
- Delegate to the identity provider (Keycloak) as the authorization server: only works when single sign-on is set
  up, needs audience mappers and client registration features per provider, and local password users could not
  connect at all.
- Keep pasted API tokens only: no per-person identity, long-lived secrets in config files.
- Opaque access tokens looked up in the database: the JWT plus a grant lookup gives the same instant revocation.
