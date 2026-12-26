# 0096. Metrics defined once, asked for by name

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0052 (connected apps), ADR-0055 (evaluations), ADR-0068 (what uses a table or column), ADR-0084 (history)

## Context
"Revenue" was written again in every query, dashboard and answer of the assistant. Each could leave out a filter and give another number. Small
open models also make most of their mistakes when they write SQL.

## Decision
- A metric is an SQL aggregate over one table, with an optional condition, a time column, the columns it may be split by, a unit and a
  description in the words people use. Engineers define metrics; the definition lives in the control database, with history and restore.
- People, the assistant and connected apps ask by name: which dimensions, which time step, which period, which filters. The platform writes the SQL,
  and shows it. The query runs with the reader's own access and limits, like any other query.
- Definitions and questions are parsed with `sqlglot` and written again from the parsed form. Subqueries, window functions, functions that read
  files and columns that do not exist are refused. Values in filters are always literals.
- A definition is saved only when the engine accepts it against the table as it is now.
- The assistant proposes a metric or a change of one when a user asks (`propose_metric`). The tool is offered only when the user speaks of metrics or
  KPIs, so that other conversations keep their shorter prompt.
- **Suggest metrics** has the model draft metrics from the columns of a table and their descriptions, never rows. Drafts that the engine refuses are
  left out. One fills in the form, and a person creates it.
- Connected apps can file a request for a new metric or a change (`request_metric`). The person sees the difference and which dashboards show the
  metric. A request is refused when somebody changed the metric in the meantime.
- The assistant is told the names and descriptions, and gets the two tools, only once a metric exists. A workspace without metrics keeps its
  shorter prompt. Three evaluation cases check that it uses a metric that fits, and does not use one that does not.
- A dashboard widget can show a metric in place of SQL. It keeps the name and what is asked of it, so it follows the definition: a change
  also drops the cached values. Its period and filters may be dashboard parameters, which are bound like in SQL widgets.
- **Used by** and the check before a column change list the metrics that read a column.

We did not add a separate semantic layer server (Cube, MetricFlow): both need their own service or project files and duplicate the catalog, for a
feature that is small on top of the parser we already use.

## Consequences
- One table per metric. For a metric over several tables, build a SQL model that joins them first. (Since ADR-0103 it can be split by columns of
  other tables.)
- Everyone who can sign in sees the definitions, also of tables they cannot read. Only the values need access to the table.
- Values run on DuckDB in the `prod` environment.
- Metrics belong to the workspace, not to a project. Project files (ADR-0087) name the metric of a widget, without its definition.
- **Rollback:** revert the change. The downgrade of migration `b7d9f1a3c5e8` drops the table `metric_defs` and removes the widgets that
  show a metric, because they have no SQL of their own.
