# 0087. Projects as text files

- Status: Accepted
- Date: 2026-12-25
- Refines: ADR-0026 (SQL models), ADR-0020 (dashboards), ADR-0084 (undo)

## Context
SQL models and dashboards live in the control-plane database, notebooks on a volume. They could not be reviewed in a pull request, edited with other tools or
agents, or copied to another project or installation. The history (ADR-0084) keeps 50 versions, inside one installation.

## Decision
- A project is written as text files: `openlakehouse.json`, `models/<name>.sql` with `<name>.json`,
  `dashboards/<name>/dashboard.json` with one SQL file per widget, and `notebooks/<name>.py`. Equal projects give equal files, so Git shows only real changes.
- **Files in, files out.** The server does not talk to a Git host and stores no Git credentials. The command line works in any checkout,
  so it fits every host and every CI system. The web app exports a zip file and imports a folder.
- **An import shows the changes first** and is refused when the project changed since. It saves everything or nothing.
- **An import never deletes.** What is only in the workspace is listed and left alone. What is replaced is kept as an earlier version.
- An import passes the same checks as the editors, and needs an engineer. It does not build tables, run queries or run notebooks.
- A model in the project's own schema is written without that schema, so that a copy in another project gets its own tables.

## Consequences
- A saved query used by a widget is written as its SQL. A widget keeps its saved query when that SQL did not change.
- Names identify models, dashboards and widgets: a renamed one is a new one, and the old one stays until somebody deletes it.
- When the notebook server does not answer, an export fails: notebooks that are missing from it would look deleted.
- Notebooks are files on another server, so they are written just before the database commit and put back if anything fails.
- Not in the files: schedules of pipelines, permissions, data.
- An export needs an analyst: the files contain the SQL of saved queries, which viewers cannot read.
- **Rollback:** restore the earlier version of a model or dashboard. Older versions of OpenLakehouse are not affected; no table changed.

## Alternatives
- The server clones and pushes repositories: needs stored credentials, network access and conflict handling for each host. It can be
  added on top of these files later.
- One JSON file per project: small changes to SQL would be hard to review.
