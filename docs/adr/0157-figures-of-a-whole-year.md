# 0157. Figures of a whole year are not added up over months

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0151 (queries that do not answer the question)

## Context
We asked the open model that runs on a laptop (`bonsai-2:9b`) what the US government earned with customs duties in the last twelve months, and whether that is more than a year before.
It added up `change_1y_usd` over the months. Each row of that column already compares a whole year, so the answer was 1.3 trillion dollars more. Right is about 90 billion less. The query
ran without an error, and the descriptions of such columns, "never add months", did not help.

## Decision
A fifth check in the assistant, for every model, whatever the question says. A query gets a note when it sums a column that covers a whole year in each row and does not say which period
it wants. Such a column has a name like `change_1y_usd`, `last_12m_usd` or `so_far_usd`, or a description with "never add". The note has the condition for the newest period.

There is no note when the query names one period, shows the periods or groups by them. "From December on" is not one period. In doubt there is no note, as in ADR-0151.
- The same check finds a minus between a figure for twelve months and one for a single period, such as `last_12m_usd - amount_usd`: the small model took the month for the year before. The note names
  the column that has the change since a year before.

## Alternatives
- Refuse such a query: the sum over countries in one month is right, and a rule can miss how a query says that.
- Leave the columns out of Gold: then each model has to calculate a change over a year itself, and small models get that wrong more often.

## Consequences
- Pipeline authors should write "never add months" in the description of a figure that is a stock, such as deposits, or that covers more than its row.
- **Rollback:** go back to the earlier version. Nothing is stored.
