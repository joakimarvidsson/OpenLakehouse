# 0009. Keycloak as the OIDC identity provider

- Status: Accepted
- Date: 2026-10-11

## Context
We need one identity for all UIs and engines. Polaris (external IdP mode), Trino (OAuth2), Superset (Flask-AppBuilder OAuth), JupyterHub (GenericOAuthenticator), Grafana, RustFS (OIDC per its 1.0.1 notes) and our control plane can all consume OIDC.

## Decision
**Keycloak 26.x** (Apache-2.0; 26.8.0 on Maven Central 2026-10-01) on Postgres.
- One realm, `openlakehouse`, with clients per service.
- Engine and service principals use the client-credentials flow. Polaris principals are mapped from token claims (`polaris/principal_id`, `polaris/principal_name`), as in the upstream Polaris Keycloak guide.
- Groups map to Polaris principal roles. The control plane keeps the Polaris roles in sync with Keycloak groups.
- Federation to LDAP/AD and upstream SAML/OIDC providers comes from Keycloak itself.
- Services without native OIDC (Dagster, Marquez, MLflow if needed) go behind oauth2-proxy.

## Consequences
- Mature, CNCF incubating project, Apache-2.0, with a Keycloak testcontainer used in Polaris upstream tests.
- About 0.5–1 GB of memory. Realm configuration is exported as JSON and versioned in the repo.
- The Polaris–Keycloak principal/role sync is our code and must be tested.

## Alternatives
- **Authentik**: MIT core, but some enterprise features are proprietary. **Zitadel**: AGPL-3.0 since v3 (**unverified**). **Dex**: too minimal (no user management). **Authelia**: a forward-auth focus, not a full IdP.
