# 0090. Connected coding agents work on a project as files

- Status: Accepted
- Date: 2026-12-26
- Refines: ADR-0052 (apps request, people approve), ADR-0074 (requested model edits), ADR-0087 (projects as text files)

## Context
A connected coding agent could request one new model, one new dashboard or one edit of a model at a time. Real work is a set: a new column
in one model, two models that use it, a widget that shows it and a test. Requested one by one, half of a set can be approved. Existing
dashboards and notebooks could not be changed at all. Coding agents are at their best with files, and projects have a file form.

## Decision
- MCP read tool `get_project_files` (analysts, as for the export): the files of ADR-0087. One answer has at most 100,000 characters of file
  text; the rest is listed by path and can be asked for by file or folder.
- MCP write tool `request_project_changes` (engineers, scope `mcp:write`): the new text of only the files that change, with a reason. It
  is a dry run of the import, so the same checks apply. The engine also plans each changed model (ADR-0073), and the request says what a
  removed column breaks (ADR-0068).
- The Assistant page shows a summary and each file as a diff. Approving saves all of it, or nothing, through the import as the person who
  approves. What it replaces is in the history of each model, dashboard and notebook.
- A request is refused at approval when one of its own files was changed since. Changes to other files do not stop it: everything is
  checked again together.
- The menu shows how many requests wait, from any page (`GET /actions/waiting`).
- "Always allow" rules (ADR-0056) stay limited to pipeline runs, so a person sees every change.
- The assistant in the workspace is not offered `get_project_files`. It has its own tools for this, and a small local model
  does worse with more tools and long files.

## Consequences
- Nothing can be deleted or renamed: a new name makes a copy.
- Queries of widgets are checked for being read-only, not run. The agent is told to try them with `run_sql`.
- Notebooks can contain any Python. Nothing runs on approval, but a person should read them before running them, as with any code.
- **Rollback:** every approved request can be undone per model, dashboard and notebook (ADR-0084, ADR-0088). `OLH_MCP_WRITE_TOOLS=false`
  turns all requests off. No migration.
