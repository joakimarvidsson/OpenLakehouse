# 0059. The agent drafts dashboards that the user creates

- Status: Accepted
- Date: 2026-12-22
- Refines: ADR-0020 (dashboards), ADR-0045 (workspace agent), ADR-0058 (drafted SQL models)

## Context
A good answer is often worth keeping on a dashboard. Building one by hand means a query, a chart type and field
names for every widget. A model can draft all of that, but small models often name a chart field that the query
does not return, and the widget would then show an error only after it was saved.

## Decision
- Agents of analysts and above get a `propose_dashboard(name, description, widgets)` tool with 1 to 6 widgets. Each
  widget is a title, a DuckDB query, a chart type (KPI, bar, line, area, scatter or table) and its x and y columns.
- It creates nothing. The turn returns a "New dashboard" card that lists the widgets and their SQL. **Create
  dashboard** calls the regular `POST /api/dashboards` as the user.
- Every widget is checked before it is proposed: the chart spec, the read-only SQL guard, and then the query itself,
  run through the audited `run_sql` tool as the caller with a limit of one row. Chart fields must be columns of the
  result. All problems go back to the model together, so it can fix the draft in one step.
- Row values from these checks are never sent to the model, only column names, so the cloud rules of ADR-0045 do not
  change.
- The platform, not the model, lays the widgets out: KPI tiles first, then charts two to a row.
- New eval case `draft_dashboard`: the widgets must show the overall total and each customer's total.

## Consequences
- Checking a draft runs up to six queries, each with the usual timeout and row limit and the caller's own access.
- Drafted dashboards have no parameters, refresh schedule or Trino widgets. The user adds those after creating it.
