# 0084. Every change to a SQL model or dashboard keeps the version before it

- Status: Accepted
- Date: 2026-12-25
- Refines: ADR-0020 (dashboards), ADR-0026 (SQL models), ADR-0061 and ADR-0062 (changes the assistant proposes)

## Context
The assistant and connected apps can propose changes to SQL models and dashboards, and one click applies them. What they replaced was
gone: neither the database nor the audit log kept it. Tables have Iceberg snapshots, but the definitions that build them had nothing.

## Decision
- A new table, `asset_versions`, gets the full earlier content of a model or dashboard in the same transaction as each change: who
  wrote it, who replaced it, when, and whether that was an update, a deletion or a restore. A change that changes nothing keeps nothing.
- The current state is not stored a second time. Models and dashboards from before this decision need no migration.
- Going back passes the same checks as a normal edit: the project must still compile, and widgets must still be allowed. What it replaces
  becomes a version too, so going back can be undone.
- Deleted models and dashboards can be restored. A dashboard keeps its id, its owner and the ids of its widgets, so links still work.
- Who may change something may see its versions and go back: engineers for models, the owner and engineers for dashboards.
- The latest 50 versions of each are kept. Deleting a project removes the versions of its models.
- The read-only tool `model_history` (engineers) shows the assistant and connected apps what changed. The assistant undoes a change by
  proposing an edit with the earlier SQL, which the user sees as a diff.

## Alternatives
- Git for SQL models: better for review and for work outside the workspace, and still planned. It needs credentials and a remote, and
  does not cover dashboards.
- Reading earlier content from the audit log: it does not hold content, and should not.

## Consequences
- Restoring a model does not rebuild its table. The History view says so.
- Text that someone removes from a model or dashboard stays readable in its versions for those who may edit it.
- Rolling back this feature: the migration's downgrade drops the table, and nothing else depends on it.
