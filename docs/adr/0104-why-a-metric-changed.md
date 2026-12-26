# 0104. Find out why a metric changed

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0096 (metrics defined once), ADR-0097 (alerts), ADR-0103 (dimensions from other tables)

## Context
"Why did revenue drop last month?" is the question that follows every metric and every alert. To answer it, somebody splits the metric by one column
after another in two periods and compares the lists. A small model can do that with its own queries, but it takes many steps, and nothing stops it
from comparing periods of different lengths or from making up a cause.

## Decision
- The platform does the comparison, without a model. It takes two periods and each dimension of the metric (at most 10), and returns the groups that
  changed the most, with both values.
- The last complete month is compared with the month before unless the question says otherwise. A period that has just begun is compared with the same
  number of days of the one before. A year earlier is also possible.
- The dimension that tells the most comes first: the one with the group that differs the most from what it would be had every group changed alike. If
  everything fell by 20%, no group explains it, and none is put forward.
- For sums and counts, the changes of the groups add up to the whole change. For averages, ratios and distinct counts they do not, and the answer
  says so. Their groups are ranked by their change times their number of rows.
- It is on the Metrics page under **What changed**, in the API, as the tool `explain_metric_change` for connected apps, and in the assistant when somebody asks
  why. The result starts with a summary in words, so that a small model only has to pass it on. The model is told that the numbers say where it
  changed, not what caused it.
- The queries run with the reader's own access, and are in the query history like others.

## Alternatives
- Let the model write the queries: many steps for a small model, and nobody checks that the periods match and the groups add up.
- A search over combinations of dimensions ("phones in Sweden"): more queries and results that are harder to read. Filter by the first group and ask
  again instead.

## Consequences
- Each question runs one query for the total and one per dimension.
- **Rollback:** revert the change. Nothing is stored, and there is no migration.
