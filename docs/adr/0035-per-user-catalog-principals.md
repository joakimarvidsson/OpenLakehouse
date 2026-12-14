# 0035. Per-user Polaris principals for interactive catalog access

- Status: Accepted
- Date: 2026-12-14
- Refines: ADR-0003 (Polaris catalog), ADR-0024 (API tokens)

## Context
Until now the control plane talked to Polaris with two shared service principals: `olh_writer` for engineers,
admins and pipelines, and `olh_reader` for analysts and viewers. Polaris enforced the read/write split, but it
could not tell users apart: its events and logs showed only two identities, a credential leak of one principal
affected everyone, and any later finer-grained grant (per namespace or per table) could only be per access level.
Databricks Unity Catalog authorizes every request as the calling user.

## Decision
1. **One Polaris principal per caller.** Each user and service account that uses the catalog interactively gets a
   principal `olh_u_<id>`, created on first use by the control plane with the root credential. Its secret is
   stored Fernet-encrypted in `catalog_principals` (migration `a4c6e8f0b2d5`) and is never returned by the API.
2. **Membership follows the platform role, sessions follow the effective role.** Every caller's principal is in
   the principal role `olh_readers`; engineers and admins are also in `olh_writers`. A catalog session always
   requests exactly one of them with the OAuth scope `PRINCIPAL_ROLE:<role>`, chosen from the caller's effective
   role for the request (an analyst-scoped API token of an engineer gets a reader session). So Polaris, not only
   the API, refuses writes from read sessions.
3. **Lifecycle.** Lowering a user's role (admin page or identity-provider groups at SSO sign-in) revokes
   `olh_writers`; disabling a user or service account deletes its principal. Cached catalog clients and DuckDB
   engines of that caller are dropped at once. A Polaris failure during these updates is logged and audited
   (`catalog.principal.sync`, outcome `failed`) rather than blocking the admin action, which is safe because of 2.
4. **Scope.** The Data Explorer, SQL editor (DuckDB execute, export, schema), MCP tools, feature-view checks,
   SQL-model previews and promotions run as the caller. Pipelines, schedules, dashboards (shared result cache),
   Trino and Spark keep the service principals; a run records who triggered it. Per-caller DuckDB engines are
   kept for the 16 most recently active callers and recycled every 20 minutes like the shared ones.
5. **Visibility.** The table Access tab shows the caller's principal and role; admins list principals (owner,
   roles, last use, never secrets) at `GET /api/catalog/principals`.
6. **Switch.** `OLH_CATALOG_USER_PRINCIPALS=false` returns to the shared service principals.

## Alternatives considered
- **Token exchange / impersonation**: Polaris 1.x has no delegated user tokens for an external IdP in this setup;
  managing our own principals works with the internal realm today and can move to federated principals later.
- **One principal per platform role** (four principals): still no individual identity in Polaris.

## Consequences
- Polaris holds one principal per active user (cheap; principals are rows in its metastore).
- First access of a new user costs a few management API calls (create, assign role).
- Grants stay per catalog role. Namespace- or table-level grants per user are now possible but not implemented.
