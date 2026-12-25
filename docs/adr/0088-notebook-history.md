# 0088. History and undo for notebooks

- Status: Accepted
- Date: 2026-12-25
- Refines: ADR-0019 (notebooks), ADR-0084 (undo for SQL models and dashboards), ADR-0087 (projects as files)

## Context
SQL models and dashboards can be undone (ADR-0084), notebooks could not: a deletion or a bad edit was final. Importing a project from
files (ADR-0087) promises that what it replaces can be restored, so it could not include notebooks.

## Decision
- Notebooks use the same table of versions as models and dashboards, with their source as content.
- The API keeps a version before it saves, deletes, restores or imports a notebook. The version is saved first: a change without a way
  back cannot happen.
- **The editor saves the file itself**, without the API. So the source is kept when a session is opened, and everything done in the
  session is one change. Opening it again without a change adds nothing.
- A renamed notebook keeps its history. Deleted notebooks are listed and can be restored.

## Consequences
- Steps within one editor session cannot be told apart, and two people in the editor at once share one history entry.
- Changes made by code that runs in the notebook server are seen only when the notebook is opened or changed the next time.
- An editor that is still open can save over a restored notebook; the page says so.
- The control-plane database grows by up to 50 sources of at most 1 MiB for each notebook.
- **Rollback:** older versions of OpenLakehouse ignore these rows. No table changed.

## Alternatives
- A Git repository on the notebooks volume: notebook code can write there, so its history could not be trusted.
- A copy every few minutes: more versions than anyone reads, and the control plane does not see that volume (ADR-0019).
