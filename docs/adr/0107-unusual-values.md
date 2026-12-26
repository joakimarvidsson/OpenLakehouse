# 0107. Alerts for unusual values

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0097 (alerts on metrics), ADR-0106 (alerts by asking)

## Context
An alert needed a limit, and people often do not know a good one: 500 visits are normal on a Tuesday and strange on a Sunday. "Warn me when something
looks wrong" had no answer.

## Decision
- An alert can watch for something **unusual**: how far the last complete period is from the metric's own history. It is an alert when the distance is
  more than 3 times the usual spread.
- The history is the 8 quarters, 12 months or 12 weeks before. A day is compared with the same day of the 8 weeks before, because most numbers have a
  weekly rhythm. With fewer than 5 earlier values there is no answer, and the alert says so.
- The middle is the median, and the spread is the median distance from it, scaled to a standard deviation. One odd period in the past neither moves the range
  nor widens it. When the history hardly varies, 1% of the middle counts as the spread.
- The alert shows the usual range next to the value: "Now 125, usually 160 to 200".
- It is arithmetic, without a model, and runs one query.

## Alternatives
- A forecasting model: better with trends and yearly seasons, but it has to be trained and explained for each metric. The rule here can be checked by
  hand. A metric that grows quickly will look unusual more often; an alert on the change in percent fits it better.

## Consequences
- **Rollback:** revert the change. The downgrade of migration `b9d2f4a6c8e1` deletes the alerts for unusual values, which the version before cannot read,
  and drops the column `usual`. Other alerts stay.
