# 0114. Share a restricted schema with a group

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0039 (users and groups from the identity provider), ADR-0110 (share a restricted schema with people)

## Context
A restricted schema could be shared with one person at a time. When somebody joined or left the payroll team, an admin had to remember to change the
list here too, and a forgotten name kept its access.

## Decision
- An admin shares a restricted schema with a group that the identity provider pushes over SCIM. Everyone who is in the group can read it, as long as
  they are in it. The group need not map to a platform role.
- It uses the role `olh_schema_<name>` of ADR-0110, so Polaris enforces it, with the same limits: only the signed-in person gets it, never the
  assistant, connected apps, notebooks or API tokens.
- **Membership is looked up for each new catalog session**, not copied. When the provider removes somebody, their open sessions are dropped at once and
  the next one does not ask for the role, also when Polaris does not answer.
- A share belongs to the group itself, not to its name. Renaming the group keeps it, and a new group with an old name gets nothing.
- Deleting the group, or lifting the restriction, ends the share. What a person was given by name stays until an admin takes it away.

## Alternatives
- Groups from the single sign-on token: they are only known when somebody signs in, so leaving a group would take effect at the next sign-in.
- Groups that are made in the workspace: a second list of who is in which team, which is what this should avoid.

## Consequences
- Without SCIM there are no groups, and the choice is not shown. Sharing with people works as before.
- When one change of a group's members is refused, the changes before it in the same request now take effect at once for roles and access too.
- **Rollback:** stop sharing, or revert the change. The downgrade of migration `a7c9e1b3d5f2` drops the list of group shares, and the version before
  looks at people only, so nobody keeps access through a group.
