# 0197. On a pull request, ask only the sources whose own code changed

- Status: Accepted
- Date: 2026-12-27
- Builds on: ADR-0115 (a weekly run against each source), ADR-0042 (which jobs a change needs)

## Context
The workflow `live-data.yml` runs the pipelines against more than 30 public services. It ran for all of them on every release, because each release writes its number into every domain's
`pyproject.toml`. That downloads gigabytes from services that others pay for, and a service that refuses GitHub's machines, as the College Scorecard does now, made every release red without
a change of its own.

## Decision
- On a pull request, `scripts/live_domains.py` reads the difference and picks the domains with a changed file. A new version number alone does not count, a new dependency does.
- A change of the workflow itself asks all sources.
- Every week, and when started by hand, all sources are asked, as before. The list comes from the domains that have a `tests/live.py`, so none can be forgotten.

## Consequences
- A source that changed or refuses is noticed within a week, not at the next release.
- A change in the shared download code of `apps/api` asks no source on a pull request. That was so before.
- **Rollback:** go back to the earlier version of the workflow.
