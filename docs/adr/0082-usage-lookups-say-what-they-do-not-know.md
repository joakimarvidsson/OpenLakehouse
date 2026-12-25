# 0082. Usage lookups say what they do not know

- Status: Accepted
- Date: 2026-12-23
- Refines: ADR-0068 (what uses a table or column), ADR-0078 (common slips)

## Context
Asked "I want to drop customer from the orders table. Who still uses it?", `bonsai-2:9b` looked up a table `orders.customer`, then
the table `dim_customers`, and answered "You can safely drop it" (run 51250057747). A SQL model and a dashboard use the column. This
question failed in every full run, and a wrong answer here can cost data.

## Decision
The agent adds a note to the result of `table_usage`:
- When the table does not exist but its name is a column, the note lists the tables with that column and how to ask about it.
- When nothing is known to use it, the note says what was looked up, that notebooks and outside tools are not tracked, and not to call
  it safe to drop.

When an engineer's agent reads one SQL model, a note says that `propose_model_edit` changes it and a query does not. The model had
proposed a query when it was asked to filter a SQL model.

## Consequences
- The MCP tools and the API return the same as before; only the assistant's model sees the notes.
