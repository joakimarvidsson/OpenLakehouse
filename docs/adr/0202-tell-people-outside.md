# 0202. Tell people outside the platform about failed runs and alerts

- Status: Accepted
- Date: 2026-12-27
- Builds on: ADR-0097 (alerts on metrics), ADR-0071 (runs nobody was watching), ADR-0070 (which left this open)

## Context
A failed run and an alert that reached its limit were only visible to those who opened the platform. ADR-0070 left out e-mail and chat because it was open where answers with data may be sent.
The bundled Prometheus rules need another service to send anything and do not know metrics of the business.

## Decision
- **Admins name the destinations** under Settings, Notifications: Slack or Mattermost, an [ntfy](https://ntfy.sh) topic, e-mail, or any webhook. Nothing is sent until one exists. Everything can be hosted by the user
  and nothing costs money.
- **A message holds no data.** It says which pipeline failed or which metric reached its limit, and links to the page, where the usual rights apply. Error texts are left out, since they can hold values and addresses, and so are
  names of people.
- **An alert stays private** until its owner ticks the box beside it. The page says which destinations then learn of it.
- **What is told:** runs that nobody started by hand and that will not be tried again, the same failure of the same pipeline once a day; and each time an alert reaches its limit.
- **An answer to a scheduled question** is told in the same way, where its owner ticks that. The message has neither the question nor the answer, and the link opens only for the owner.
- **Outbox:** a message is a row in the control database before it is sent, so that a restart loses none and none is written twice. What does not arrive is tried again after 1, 5, 30 and 120 minutes; then the page of the
  destinations says why. News older than an hour is not told, nor what happened while a destination was paused.
- **Webhooks** follow the open [Standard Webhooks](https://www.standardwebhooks.com) headers, with a signature when a secret is given. A receiver can tell a repeated message by its `webhook-id`.
- **Addresses** count as secrets: encrypted like all others, never returned, and not in logs. Redirects are not followed, and answers are not read. Nothing goes to this machine or to link-local addresses, such as the
  metadata service of a cloud. Without TLS only private addresses are allowed, and mail always needs it.

## Considered and not chosen
- **Apprise** (BSD-2) speaks to more than a hundred services. Its URLs decide how a secret is sent and which host is asked, which could not be checked as above, and four kinds of destinations cover the usual cases.
- **Alertmanager** is one more service, and it would have to learn about the platform's metrics and rights.
- **The error text or the value in the message**, behind a switch: people outside may have no account, and channels keep what they were sent.

## Consequences
- Dashboards are still only shown inside.
- A restored backup that runs next to the original sends its messages too: pause its destinations first.
- **Rollback:** delete or pause the destinations. The migration can be undone and removes both tables and the columns `metric_alerts.tell` and `agent_tasks.tell`.
