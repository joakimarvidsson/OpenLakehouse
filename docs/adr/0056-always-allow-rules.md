# 0056. "Always allow" rules for routine pipeline runs from connected apps

- Status: Accepted
- Date: 2026-12-18
- Refines: ADR-0052 (MCP write tools as requests), ADR-0051 (OAuth for MCP clients)

## Context
Agents often ask for the same routine change: "refresh this pipeline" with the same parameters each time. Approving
each one by hand trains people to approve without reading, which defeats the review. People need a way to say "this
app may do exactly this without asking". The way must be narrow enough that a leaked token or a confused model gains
little.

## Decision
When approving a pipeline-run request, the person can tick **Always allow**. That creates a rule:

- It covers one **app connection** (the OAuth grant, not the app's name, which anyone can reuse) and one **exact
  run**: the pipeline name and its parameters, compared as given. Other parameters, other pipelines, other request
  kinds (docs, schedules, tests) and other connections still wait for the person.
- Only pipeline runs qualify. They are idempotent jobs the platform already runs on schedules. Schedules, docs and
  data tests change configuration, so they always need a person.
- A matching request is approved at once and runs as the person, with their current role, through the same
  `approve` path as a manual approval. An engineer-only tool is not even offered to someone who has become an
  analyst. The request is stored as approved, with the rule's id, and audited as `action.auto_approve`.
- Each rule allows at most 6 approvals an hour (`RULE_PER_HOUR`). Further requests wait for the person, so a
  runaway agent cannot loop a pipeline. A person can have at most 20 rules.
- Rules are listed under Settings, Connected apps, where they can be removed (`GET /api/actions/rules`,
  `DELETE /api/actions/rules/{id}`). Disconnecting the app (revoking the grant) ends its rules, and they do not carry
  over when the app connects again.
- Requests now record the grant they came from (`action_requests.grant_id`, migration `f5b7d9a1c3e6`). The access
  token's principal carries `grant_id`.

## Consequences
- Routine refreshes no longer need a click each time, and every other change still needs a person.
- What a rule allows is visible in one place, and it is easy to take back.
- A leaked token with a rule can start that one run, at most 6 times an hour, as the person, and every run is
  audited.

## Alternatives considered
- Rules by app name: any app could claim the same name.
- Rules by pipeline with any parameters: parameters can change what a run does (dates, full refresh).
- Auto-approving everything from trusted apps: it removes the review that ADR-0052 exists for.
