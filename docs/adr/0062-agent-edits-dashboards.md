# 0062. The agent proposes changes to one dashboard widget at a time

- Status: Accepted
- Date: 2026-12-22
- Refines: ADR-0059 (drafted dashboards), ADR-0061 (model edits as a diff)

## Context
Dashboards grow after they are created: "add the number of orders", "make that a line chart". Sending a whole
dashboard back through a model would risk losing widgets, layout and settings that nobody mentioned.

## Decision
- Two read tools for every MCP client and the workspace agent: `list_dashboards` and `get_dashboard`. They return
  widget definitions, never results, which is what `GET /dashboards` already shows to viewers.
- Agents of analysts and above get `propose_dashboard_widget`. It proposes one widget to add, or a change to one
  widget. A change names only what differs; the title, query and other chart settings stay as they are.
- The checks of ADR-0059 apply: the query runs read-only as the caller, chart fields must be its columns, and row
  values are not sent to the model. The user must also be allowed to edit the dashboard.
- Applying uses the regular widget routes as the user. A change sends `expected_updated_at`, and
  `PATCH /dashboards/{id}/widgets/{widget_id}` answers 409 if the widget has changed since the draft. The field is
  optional for other clients.
- A new widget goes below the existing ones.
- New eval case `add_widget`.

## Consequences
- Widgets that use a saved query, Trino or dashboard parameters are refused with the reason, and stay manual.
- Removing widgets, and changing layout, parameters or refresh schedules, stay manual too.
