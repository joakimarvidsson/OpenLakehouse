# Security policy

OpenLakehouse is pre-release software. Until a public repository with private vulnerability
reporting exists, report vulnerabilities privately to the maintainers rather than in public issues.

## What is enforced today (and tested)
- API authentication (argon2id passwords, signed JWT sessions) and role-based authorisation.
- Catalog-level read/write separation enforced by Apache Polaris.
- Short-lived, table-scoped, read-only storage credentials for read access (RustFS STS via Polaris).
- SQL engine hardening (no local/HTTP file access, no ATTACH/INSTALL/SET/COPY/secrets).
- Audit log of logins, denials, writes, exports and admin actions.

## Known limitations
- No TLS termination in the default deployment; services bind to 127.0.0.1. Use a TLS reverse
  proxy for remote access.
- No OIDC/SSO yet (Keycloak planned, M6). No API tokens/service accounts for users yet.
- Catalog grants are catalog-wide (not per namespace/table) and shared per access level.
- Row-level security and column masking are not supported.
- The Polaris root credential and RustFS root credential live in `.env`; protect that file.
