# 0097. Alerts on metrics, without a model

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0096 (metrics), ADR-0069 (questions on a schedule), ADR-0070 (answers on the home page)

## Context
People want to know when a number goes wrong without looking every day. Asking the assistant on a schedule works, but a model is slow for that and
can be mistaken about whether 24.8 is below 25.

## Decision
- An alert is a limit on a metric: its value is above or below a number, for all data or for the last complete day, week, month, quarter or
  year. Or its change in percent from the period before is.
- Only complete periods are compared, in the time zone of the person. Today is never compared with a whole yesterday.
- The check is a query from the metric's definition and a comparison. No model is involved. The assistant comes in after that: the alert links to
  a question that asks it why.
- No data is not an alert, and is shown as such. An error stays on the alert and shows on the home page, so that a broken alert is not silent.
- An alert belongs to one person and is checked with that person's rights at that moment. At most 50 per person, at most once an hour each.
- Alerts are created by people who are signed in, not by apps or tokens.
- Alerts are shown on the home page and counted in the menu. Nothing is sent outside the platform, as decided in ADR-0070.

## Consequences
- An alert is seen when its owner opens the workspace.
- An alert refers to a metric by name. When the metric is deleted the alert says so, and works again when the metric is restored.
- **Rollback:** revert the change. The downgrade of migration `c1e3a5b7d9f2` drops the table `metric_alerts`; nothing else refers to it.
