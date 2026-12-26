# 0106. Set an alert by asking

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0097 (alerts on metrics), ADR-0105 (alerts say why)

## Context
"Tell me when visits fall by more than 20%" is how people ask for an alert. The assistant could only propose to answer a question every morning, which
runs a model each time, or send the user to a form.

## Decision
- The assistant proposes the alert with `propose_metric_alert`, for people who may set one themselves (analysts and up). As with every proposal, nothing
  is set until the user confirms it.
- The proposal is checked like the form: the metric, its dimensions, the schedule and the limit. "A fall of 10%" is a change below -10. A limit of
  +10 with "below" would nearly always be reached, so it goes back to the model.
- The platform looks at the metric once and shows what it is now. The user sees before confirming whether the alert would show at once.
- The tool is only offered when a metric exists and the user talks about being told something, so that other conversations keep a short prompt.

## Alternatives
- Connected apps that request alerts: an alert is private to a person and is shown to that person, so it stays with the workspace.

## Consequences
- **Rollback:** revert the change. Alerts that were set stay; they are the same as those from the form.
