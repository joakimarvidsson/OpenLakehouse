# 0039. SCIM provisioning and single logout

- Status: Accepted
- Date: 2026-12-14
- Refines: ADR-0032 (single sign-on)

## Context
Single sign-on (ADR-0032) creates accounts at first sign-in and refreshes roles at each sign-in. Two gaps remain for
an organisation that runs an identity provider: someone who leaves keeps a valid workspace session (up to the token
lifetime) and keeps an account that only an admin can disable, and nobody can be given access before their first
sign-in. Enterprise platforms answer both with SCIM provisioning and IdP-driven sign-out.

## Decision
1. **Sessions can be ended.** Each user has a session epoch; session and notebook tokens carry the epoch they were
   issued at (`sep`), and a token whose epoch is older than the user's is refused ("Signed out; sign in again").
   Incrementing the epoch ends every session of that user at once without a token deny-list. API tokens are
   separate, revocable credentials (ADR-0024) and are not affected.
2. **Sign out everywhere.** `POST /api/auth/logout` (interactive sessions only) ends all the caller's sessions and,
   for single sign-on users whose provider advertises `end_session_endpoint`, returns the RP-initiated logout URL;
   the workspace's Sign out sends the browser there, so the provider session ends too. An admin disabling an
   account, or resetting another user's password, also ends its sessions.
3. **OpenID Connect back-channel logout.** `POST /api/auth/oidc/backchannel-logout` accepts the provider's logout
   token: signed by the provider's JWKS, issued by the configured issuer to this client, carrying the back-channel
   logout event and `sub`, no `nonce`, at most 5 minutes old, each `jti` accepted once. It ends the sessions of the
   account bound to that subject. Tokens that identify only a session (`sid` without `sub`) are refused: the
   workspace keeps no provider session ids.
4. **SCIM 2.0** (RFC 7643/7644) at `/api/scim/v2` with a bearer token `OLH_SCIM_TOKEN` (404 without it): Users and
   Groups with list (filter `userName`/`externalId`/`displayName eq`), get, create, replace, patch and delete;
   ServiceProviderConfig, ResourceTypes and Schemas for discovery. No bulk, sort or ETags.
5. **Roles follow SCIM groups through the same `OLH_OIDC_ROLE_MAP`** as single sign-on (highest wins, else
   `OLH_OIDC_DEFAULT_ROLE`), so a user's access is the same whichever path last touched it. A provisioned user is
   enabled only while `active` and mapped to a role; losing either disables it, ends its sessions and removes its
   catalog principal (ADR-0035). DELETE disables the account and hides it from SCIM; rows are never removed so the
   audit trail keeps its name, and the username stays taken.
6. **Binding.** SCIM creates single-sign-on-only accounts (no password). The first sign-in whose username matches a
   provisioned, not yet bound account binds the provider subject to it. Local accounts and accounts created by other
   routes are never bound by name and SCIM cannot see or change them (no takeover in either direction).

## Alternatives considered
- **Short token lifetimes instead of revocation**: still leaves a window, and forces frequent re-authentication.
- **A deny-list of token ids**: per-token state that must be shared and pruned; the epoch is one integer per user.
- **Front-channel logout**: depends on the browser loading an iframe of the workspace; unreliable with third-party
  cookie blocking and does nothing when the browser is closed.
- **Roles from a custom SCIM attribute** (e.g. `roles`): providers support it unevenly; groups are universal and
  already drive single sign-on.

## Consequences
- Sign out ends every session of the user, on every device; that is the intended semantics of "sign out" for a
  data platform that holds credentials.
- An identity provider must reach the API for back-channel logout (`http://api:8000` on the compose network, or the
  public URL) and the SCIM base URL `https://<workspace>/api/scim/v2`.
- The SCIM token is a strong credential (it can disable anyone provisioned and grant roles through groups): rotate it
  like the metrics token and keep it out of the browser.
