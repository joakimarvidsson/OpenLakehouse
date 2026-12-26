# 0105. An alert says which groups made the difference

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0097 (alerts on metrics), ADR-0104 (why a metric changed)

## Context
An alert says that a metric reached its limit. The next question is always which part of it moved. Since ADR-0104 the platform can work that out by
itself.

## Decision
- When an alert on a period (the last day, week, month, ...) reaches its limit, the check also compares that period with the one before. It stores the
  dimension that tells the most, with up to three groups, and shows them on the home page and on the Metrics page.
- No model is involved. The link that asks the assistant stays, for a longer answer.
- An alert without a period, or on a metric without dimensions, has nothing to compare and shows what it did before.
- It is computed with the rights of the alert's owner and is as private as the alert. When the comparison fails, the alert stays an alert.

## Alternatives
- Let the assistant explain every alert in the background: minutes of a local model for each one, for the same numbers.

## Consequences
- An alert that has reached its limit runs one more query for the total and one per dimension at each check, at most once an hour.
- **Rollback:** revert the change. The downgrade of migration `a7c9e1b3d5f8` drops the column `why`; the alerts stay.
