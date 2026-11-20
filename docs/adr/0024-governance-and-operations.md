# 0024. Governance and operations: service accounts and API tokens, a TLS front door, encrypted scheduled backups

- Status: Accepted
- Date: 2026-11-20
- Refines: ADR-0009 (OIDC identity and sessions), ADR-0014 (catalog-enforced access), ADR-0015 (lite scheduler),
  ADR-0017 (control-plane pipeline runs), ADR-0019 (upstream UIs on their own origin behind nginx), ADR-0022 (MLflow
  storage identity)

## Context
M6 asks for governance and operations: programmatic access that is not a shared human password, encrypted traffic
for every browser origin, and backups that can be restored into an isolated deployment. Constraints that apply:

- A platform admin can always reach the database, so the control plane must not expose secrets it stores. Anything
  that can be replayed from a database dump is a secret leak.
- A backup archive is a full copy of the data. It must not be readable from a dump of the host or of the backup
  volume.
- Acceptance runs happen on a local deployment with no external services and no billing.

## Decision
1. **Service accounts and API tokens** (`apps/api/src/openlakehouse/tokens.py`, `routers/tokens.py`, migration
   `e7a4c2d9b1f0`).
   - A token is `olh_<id>_<secret>`. `id` is 16 hex characters and is a public lookup key. `secret` is 256 bits from
     `secrets.token_urlsafe`. The database stores only `SHA-256(salt || secret)` and the salt, so a dump cannot be
     replayed. A fast hash is adequate because the secret is random, not a password. The plaintext is returned once,
     by the create call, and never listed again.
   - A token's role is at most its creator's role at creation, and it is capped by the creator's *current* role on
     every request. Demoting or disabling the creator takes effect immediately.
   - Tokens can be expired and revoked. Revoked, expired, disabled-account and disabled-creator tokens get 401, the
     same answer as an unknown token.
   - Tokens cannot create or revoke tokens or service accounts. Only session logins can.
   - Lifecycle events (`token.create`, `token.revoke`) and refused uses (`auth.token` denied) are audited.
2. **TLS front door** (`tls-init` service, `web` nginx, `openlakehouse.ops.tls`).
   - `tls-init` is a one-shot service that creates a local CA in the `tls-ca` volume. Only `tls-init` mounts that
     volume, so the CA key never leaves it. It issues the web server certificate into the `tls-data` volume, which
     nginx reads read-only. It is idempotent and re-issues when `OLH_TLS_HOSTS` changes or the certificate is near
     expiry.
   - Every browser origin is HTTPS (web 8444, notebooks, MLflow). Plain HTTP on the web port only redirects. HSTS is
     sent on every HTTPS origin. TLS 1.2 is the minimum.
   - The API's plain HTTP port is bound to `127.0.0.1` for local tools only. Session cookies carry `Secure`.
   - Clients export the public CA certificate with `./olh up` to `.tls/<project>/ca.crt`. Tests verify against it.
3. **Encrypted scheduled backups** (`apps/api/src/openlakehouse/backup.py`, `scripts/backup.sh`, `scripts/restore.sh`).
   - The built-in `platform_backup` pipeline is what runs. The scheduler, or `POST /api/pipelines/platform_backup/runs`,
     starts it, so every backup is a recorded run with step logs and uses the normal retry policy.
   - Steps: `pg_dump -Fc` of `openlakehouse`, `polaris` and `mlflow` (when present); copy of the warehouse bucket with
     a checksum manifest; copy of the notebook files through the notebook agent (the API does not mount the notebook
     volume, ADR-0019); archive write.
   - The archive is `olh-<UTC timestamp>.tar.gz.enc`, format `OLHBK1`. It is streamed through AES-256-GCM in framed
     chunks. No plaintext archive is written to the host or the backup volume. Intermediate files live under
     `.work/<run id>/` and are removed on success.
   - The key is `OLH_BACKUP_KEY`: 32 random bytes in urlsafe base64. `./olh init` and `./olh up` generate it when it is
     missing. Backups are refused without it. The key must be kept separate from the archives.
   - Retention keeps the newest `OLH_BACKUP_RETENTION` archives (default 7).
   - Downloads are admin-only. Backup names are validated and cannot traverse the directory.
   - The `pg_dump` client is PostgreSQL 17.11's, copied from the pinned `postgres:17.11-bookworm` image, because the
     control-plane database is PostgreSQL 17 and `pg_dump` refuses newer servers.
   - Restore decrypts with the same key and loads into an isolated compose project (`scripts/restore.sh`). The
     running platform is not touched.

## Alternatives considered
- **Long-lived API keys stored in plain text or reversibly encrypted.** Rejected: a dump, or the control plane's own
  key, would reveal every token. Hashing the random secret gives the same verification without that exposure.
- **Let the operator bring a certificate.** Rejected for the default deployment: the acceptance run and local use
  need a working HTTPS origin with no external CA. A local CA still allows a real certificate later through
  `OLH_TLS_HOSTS` and the operator's own trust store.
- **Encrypt the backup volume at rest instead of the archive.** Rejected: a copied volume would be plaintext. Each
  archive is encrypted on its own, so a copy is safe wherever it goes.
- **Run `platform_backup` on Dagster in the full profile.** Rejected: the code location has neither the notebook agent
  nor the backup volume, so the notebook step saw no agent and archived an empty notebook set. The acceptance run
  caught this. The pipeline runs in the control plane in every profile (`CONTROL_PLANE_PIPELINES`).
- **Use `pg_dump` from the host.** Rejected: host versions drift. The pinned client matches the control-plane server.

## Consequences
- Losing `OLH_BACKUP_KEY` makes every existing archive unrecoverable. The env file must be kept somewhere other than
  the backups directory. This is documented in `docs/operations.md`.
- The backup set covers the control plane, Polaris and MLflow databases, the warehouse and the notebooks.
  `platform_backup` runs in the control plane in every profile, so the Dagster code location never holds the backup
  volume or a path to the notebook agent. The Dagster
  and Marquez databases are not included. Neither is needed for recovery today (PROGRESS follow-ups).
- Every browser origin depends on the local CA. Clients must trust `.tls/<project>/ca.crt` or see a certificate
  warning. Rotating the CA is a deliberate operator action (`./olh tls-rotate`).
- The API plain-HTTP port is host-local. Remote access goes through the web TLS port only.
- Token verification adds one lookup per request and one hash computation. This is acceptable at the platform's scale.
- Tokens are not yet scoped to individual resources. They inherit a capped role, which is coarser than a per-project
  grant. Finer scoping is a follow-up.
