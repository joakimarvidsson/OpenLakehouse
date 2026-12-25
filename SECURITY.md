# Security policy

## Reporting a vulnerability
Report vulnerabilities privately, never in a public issue, pull request or discussion. On GitHub use
**Security → Report a vulnerability** (a private security advisory). Include the version or commit, the profile
(lite or full), steps to reproduce and the impact you expect.

We aim to acknowledge a report within 5 working days and to agree a fix and disclosure date with you. Credit is
given in the advisory unless you prefer otherwise. Please do not test against deployments you do not own.

## Supported versions
Security fixes go into `main` and the next release. Only the latest release is supported; older releases are not
patched, so upgrade to get fixes.

## What is enforced today (and tested)
- API authentication (argon2id passwords, signed JWT sessions), service accounts with hashed API tokens shown once,
  and role-based authorisation (viewer, analyst, engineer, admin) on every endpoint.
- Catalog-level read/write separation enforced by Apache Polaris.
- Short-lived, table-scoped, read-only storage credentials for read access (RustFS STS via Polaris).
- SQL engine hardening (no local/HTTP file access, no ATTACH/INSTALL/SET/COPY/secrets).
- TLS on every browser origin through a local CA, HTTP only redirects, HSTS and security headers.
- Encrypted (AES-256-GCM) scheduled backups, downloadable by admins only.
- Audit log of logins, denials, writes, exports, token lifecycle and admin actions.
- Supply chain: SBOM, licence policy and secret scan (`scripts/supply-chain.sh`); released images carry SBOM and
  provenance attestations (see [docs/releasing.md](docs/releasing.md)). CI is safe for fork pull requests: no
  `pull_request_target`, a read-only token, actions pinned to commit SHAs (ADR-0043).

These controls are tested by bypassing the UI (`tests/e2e/test_02_security.py`, `tests/e2e/test_12_governance.py`).

## Known limitations
- The local CA is self-signed: clients must trust it explicitly. Put a reverse proxy with a public certificate in
  front for wider access. Every port binds to 127.0.0.1 by default (`OLH_BIND`).
- Single sign-on (OIDC) sessions are not ended by logging out of the identity provider; they expire with the
  workspace token. No SCIM provisioning; JupyterLab and MLflow origins still use workspace tokens only.
- Reading can be limited per schema, to engineers and admins (restricted schemas, ADR-0086), not per user, table, row or
  column. Row-level security and column masking are not supported.
- Names of schemas and tables, and counts and error messages of pipeline runs and data tests, are visible to every user,
  also for restricted schemas.
- The Polaris and RustFS root credentials and the backup key live in `.env`; protect that file and store the backup
  key apart from the backups.
