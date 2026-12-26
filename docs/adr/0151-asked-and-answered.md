# 0151. Queries that do not answer the question

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0083, ADR-0134, ADR-0136 and ADR-0141 (hints for small models)

## Context
We asked the open model that runs on a laptop (`bonsai-2:9b`) questions about the full real tables. "Which three countries sold the most US government debt over the last year?" got a
neat table with the three biggest buyers since 2020. The query ran without an error, so nothing told the model, or the user, that it answered another question. It also wrote a table
without the catalog, and repeated that query until it gave up, and looked for "10-year" in the wrong column.

## Decision
Four checks in the assistant, for every model. Each gives the model a note that says what to change, and never changes a result.
- **The period.** The question names one ("the last year", "past 5 years"), and the query uses no column of a date or a period: the note has the condition, with the table's newest day.
- **The direction.** The question asks who sold, lost or fell the most, and the query puts the highest first in a column whose description says that it is below zero then.
- **The column.** A text that is not in the column, but in another one of the same table, is named with that column.
- **The catalog.** `gld_debt.fct_auction` is read as `lakehouse.gld_debt.fct_auction`, as there is no other.

The first two look only at words that leave little doubt, because a wrong note costs a step, and with this model minutes. Descriptions of columns say "below zero" where that is possible.

## Alternatives
- A second model that judges each answer: twice the time on a laptop, and it makes the same mistakes.
- Longer instructions: small models follow a note next to the result better than a rule far above it (ADR-0134).

## Consequences
- Pipeline authors should write "below zero" in the description of figures with a sign. The check works from it.
- **Rollback:** go back to the earlier version. Nothing is stored.
