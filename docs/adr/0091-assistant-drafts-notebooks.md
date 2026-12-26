# 0091. The assistant drafts notebooks without writing Python

- Status: Accepted
- Date: 2026-12-26
- Refines: ADR-0019 (notebooks), ADR-0059 (the assistant drafts dashboards)

## Context
The assistant could draft queries, SQL models and dashboards, but not notebooks. Python that a model writes would run with the role and
the network access of the person who opens the notebook. A name of a table or a comment on a column can contain instructions for the
model, so a person would have to check each line. Small local models also make many mistakes in the rules of marimo notebooks.

## Decision
- Engineers' agents get `propose_notebook`: a project, a title and 1 to 8 steps. A step is what a dashboard widget is (title, SQL, chart)
  and a text. Every query is run for one row as the user, with the same checks and messages as for widgets.
- OpenLakehouse writes the marimo code. Text from the model is always a string in it, without HTML and without images, which would load
  an address of the model's choice.
- The card shows the steps with their SQL. Only the user creates the notebook, through the normal route. Nothing runs until they open or
  run it.

## Consequences
- The assistant cannot write other Python, or change an existing notebook. The person continues in the editor. Coding agents that the
  user connected can request changes to any notebook as a diff (ADR-0090).
- A result has at most 10,000 rows in the notebook, as in the templates.
- **Rollback:** delete the notebook; deleted ones can be restored (ADR-0088). No migration.
