# 0111. Goals on metrics

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0096 (metrics defined once), ADR-0108 (review of all metrics), ADR-0109 (forecasts)

## Context
"Are we on track this month?" needs a goal, the value so far, and an idea of the days that are left. Dividing the value so far by the days that passed is
wrong when weekends or the end of the month differ.

## Decision
- A metric can have one goal: at least or at most a value in each week, month, quarter or year. It is part of the definition, so it has versions, can be
  undone, and is set by asking the assistant, which proposes the change.
- For a sum or a count, the expected end is what the complete days gave plus a forecast of the days that are left. The range comes from how wrong such
  sums were on the recent past. For an average or a ratio, it is the value so far.
- The answer is one of: reached, on track, could go either way, behind, missed, or too early to say. "On track" means that also the bad end of the range
  reaches the goal.
- Days after the newest data are forecast and not counted as zero.
- It shows on the page of the metric and in the review of all metrics, and the assistant reads it there.

## Alternatives
- A table of goals next to the metrics: several goals per metric, but it would need its own versions, checks and way to ask for a change.

## Consequences
- A client that does not know goals and saves a metric keeps the goal that is there.
- **Rollback:** revert the change. The downgrade of migration `d3f5b7c9e1a2` removes the goals and nothing else.
