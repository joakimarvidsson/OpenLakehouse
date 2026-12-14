# 0032. Single sign-on with OpenID Connect

- Status: Accepted
- Date: 2026-12-14
- Refines: ADR-0005 (local users and roles), ADR-0024 (governance and operations)

## Context
M6 part 2 lists single sign-on. Teams already run an identity provider (Keycloak, Authentik, Entra ID, Okta,
Google) and want workspace access and roles to follow it instead of a second set of passwords. The workspace
issues its own short-lived JWTs (ADR-0005) that every API route, the notebook origin and the MCP server already
understand, so SSO only has to decide *who* gets such a token.

## Decision
1. **OpenID Connect authorization-code flow with PKCE (S256), confidential client.** Configured by
   `OLH_OIDC_ISSUER`, `OLH_OIDC_CLIENT_ID`, `OLH_OIDC_CLIENT_SECRET`, `OLH_OIDC_REDIRECT_URL` (optional
   `OLH_OIDC_DISCOVERY_URL`). Any compliant provider works; Keycloak is the tested one. Unset issuer = SSO off.
2. **Stateless flow binding.** `/api/auth/oidc/login` puts `state`, `nonce`, the PKCE verifier and `next` in a
   signed, 10-minute, `HttpOnly; Secure; SameSite=Lax` cookie scoped to `/api/auth/oidc`. The callback refuses a
   missing, expired or mismatched cookie, so a stolen or forged callback URL cannot log anyone in.
3. **Strict ID-token checks.** Signature against the provider's JWKS (RS/PS/ES algorithms only; `none` and HS*
   refused; unknown `kid` triggers one JWKS refresh), `iss`, `aud`, `azp`, `exp`, `iat`, `sub` and `nonce`
   required, 60 s leeway. The access token is never used by the workspace.
4. **Roles come from the provider at every sign-in.** A claim (`groups` by default) maps to a role through
   `OLH_OIDC_ROLE_MAP` (`olh-admins=admin,…`); the highest mapped role wins; Keycloak's `/group` paths are accepted.
   No mapped group and no `OLH_OIDC_DEFAULT_ROLE` = refused. Admins cannot change an SSO user's role or password
   in the workspace (422); they can still disable the account, which wins over the provider.
5. **Just-in-time accounts, no takeover.** First sign-in creates a user with `auth_source="oidc"`, a stable
   `external_id` (`<issuer>|<sub>`) and an unusable password hash. A username that already belongs to a local
   account is refused rather than linked. Password login is refused for SSO accounts.
6. **Token hand-off in the URL fragment.** The callback 303-redirects to `/login#sso_token=…`; fragments never
   reach a server, a log or a `Referer`. The login page adopts the token and scrubs it from the address bar.
7. **Audit.** `auth.sso`, `auth.sso.provision`, `auth.sso.role` (role changes) and `auth.login` events.

## Consequences
- Local admin login keeps working, so a broken provider never locks the workspace out.
- Logging out of the provider does not end an already issued workspace session (it expires with its JWT TTL).
  Single logout, SCIM provisioning, OIDC for JupyterLab/MLflow origins and OAuth for MCP clients are follow-ups.
- Tests: `apps/api/tests/test_oidc.py` (fake provider for every failure path, plus a real Keycloak run when
  `OLH_OIDC_TEST_KEYCLOAK` is set), `tests/e2e/test_19_sso.py` against Keycloak 26.8.2 with the test realm
  `infra/compose/fixtures/keycloak-realm.json`, `apps/web/src/pages/Login.test.tsx`.
