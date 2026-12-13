# 0001. Record architecture decisions

- Status: Accepted
- Date: 2026-10-11

## Context
OpenLakehouse integrates about 20 third-party OSS components, and their versions, licenses and governance change quickly. In 2025–2026 alone: MinIO was archived, Soda Core moved to ELv2, GX Core moved to Fivetran stewardship, dbt Labs merged with Fivetran, and SQLMesh moved to the Linux Foundation. We need a durable record of *why* each choice was made, so that each one can be revisited when the facts change.

## Decision
We use lightweight **MADR**-style ADRs in `docs/adr/NNNN-title.md`, with these sections: Status, Context, Decision, Consequences, Alternatives.
- Statuses are Proposed, Accepted, Deprecated, or Superseded by NNNN.
- Evidence (versions, licenses, dates) lives in `docs/research/component-matrix.md`. ADRs link to it instead of duplicating it.
- An ADR is immutable once Accepted. To change a decision, write a new ADR that supersedes it.
- Any change that adds a component or changes its license class requires an ADR.

## Consequences
- Reviewers can trace each decision back to evidence. Quarterly license and maintenance reviews update the research docs and, where needed, supersede ADRs.
- The cost is a small writing overhead per decision.

## Alternatives
- Wiki pages: they drift from the code and are not reviewed in PRs.
- Nygard-format ADRs: similar, but MADR's "Alternatives" section is more useful for component selection.
