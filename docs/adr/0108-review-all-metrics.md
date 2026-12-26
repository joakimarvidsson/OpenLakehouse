# 0108. Review all metrics at once

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0096 (metrics defined once), ADR-0107 (what is usual)

## Context
Alerts tell a person about the metrics they chose to watch. "Is anything unusual this week?" and "how did our numbers do?" are about all of them. A
small model that asks for each metric in turn runs out of steps after a few.

## Decision
- The platform reviews every metric with a time column: its value in the last complete day, week, month or quarter, its change, and whether that is
  unusual for its own history (ADR-0107). Unusual ones come first.
- It is on the Metrics page under **How the numbers are doing**, in the API, as the tool `review_metrics` for connected apps, and in the assistant. A
  scheduled question such as "every Monday, summarize how our metrics did" uses it too.
- The result starts with a summary in words. A metric that cannot be read says why and stops no other.
- At most 30 metrics, one query each, only when somebody asks. It runs with the reader's own access.

## Alternatives
- Compute the review in the background and store it: faster to show, but it would need a reader whose access fits everybody.

## Consequences
- **Rollback:** revert the change. Nothing is stored, and there is no migration.
