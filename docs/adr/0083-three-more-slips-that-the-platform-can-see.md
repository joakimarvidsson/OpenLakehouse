# 0083. Three more slips that the platform can see

- Status: Accepted
- Date: 2026-12-25
- Refines: ADR-0065 (table docs), ADR-0078 (common slips), ADR-0079 (role limits)

## Context
After ADR-0082, `bonsai-2:9b` failed 3 of the 15 questions of the five weakest cases (run 51265205462):
- Asked for order amounts per country, it proposed `SELECT SUM(amount) ... GROUP BY customer`: totals that do not say whose they are.
- Asked to describe the column `amount`, it put the text in the description of the table, which would have replaced that one.
- Asked by an analyst to run `daily_orders`, it searched for a table of that name and showed rows of another.

## Decision
- A proposed query that returns none of the columns it groups by goes back once. Proposing exactly the same query again is accepted, as
  for a query without rows. The result of `run_sql` gets a note. Only plain columns in the outermost GROUP BY are judged.
- A table description that starts by naming one of the table's columns as a column goes back, when no column description is given. This
  holds for the assistant's own drafts; `request_table_docs` for connected apps is unchanged.
- A table search for exactly the name of a pipeline says that it is one, and what this user's role allows.

## Consequences
- Each table search also reads the list of pipelines from the control database.
