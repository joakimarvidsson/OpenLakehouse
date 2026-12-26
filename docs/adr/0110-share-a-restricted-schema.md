# 0110. Share a restricted schema with people

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0035 (a catalog principal per user), ADR-0086 (restricted schemas)

## Context
A restricted schema was closed to every viewer and analyst. If the payroll analyst needed the salaries, the choice was to make that person an engineer,
who may change every table, or to open the schema for everybody.

## Decision
- An admin shares a restricted schema with chosen viewers and analysts. They can then read its tables, in every environment, and nothing else changes.
- **Polaris enforces it.** Each shared schema has a role `olh_schema_<name>` that reads that schema only. The people it is shared with get the role on
  their own principal, and their reading sessions ask for it next to the readers' role.
- **Taking it away does not depend on Polaris.** A session asks only for the roles that the workspace has on record, so the access ends with the record,
  even when Polaris does not answer. Open sessions are dropped at once.
- **Only the person gets it.** It holds for someone who is signed in to the workspace, in the Data Explorer, the SQL editor, exports, metrics and their
  own metric alerts. The assistant, connected apps, notebooks and API tokens read without it, as they do for engineers (ADR-0086): what they read may go
  to a model or be stored where others see it.
- Lifting a restriction ends its shares. Restricting the schema again starts with nobody.

## Alternatives
- Checks in our SQL service: rejected for the same reason as in ADR-0086, other engines go around them.
- Shares with groups: groups come from the identity provider and only some installations have one. Added in ADR-0114 on the same roles.

## Consequences
- Dashboards, Trino and Spark use shared service principals, so they show the data only to engineers. Dashboards say that the schema is restricted.
- It needs a principal per user, which is the default. With `OLH_CATALOG_USER_PRINCIPALS=false`, sharing is refused.
- Table credentials that were handed out before stay valid for up to an hour, as with a restriction.
- **Rollback:** stop sharing. The version before does not ask for the new roles, so after a downgrade nobody keeps access. The migration can be undone
  and deletes the list of shares.
