# ADR-0015: Built-in scheduler for the lite profile; Dagster stays the full-profile orchestrator

> Amended by [ADR-0017](0017-dagster-executor-full-profile.md): the built-in scheduler is the trigger
> authority in both profiles; Dagster executes runs in the full profile.

- Status: Accepted
- Date: 2026-10-11

## Context
M2 requires schedules, backfills and retries. ADR-0007 picked Dagster OSS for orchestration, and
ADR-0013 introduced an in-process executor so the lite profile runs without extra services.
Running Dagster (webserver + daemon + its own Postgres schema) just to get a cron trigger would add
roughly 1 GB RAM and two containers to the lite profile, and the lite profile is meant to run on a
laptop.

## Decision
- The control plane gets a small scheduler thread (`pipelines/scheduler.py`) that fires cron
  schedules, dispatches delayed retries and advances backfills one window at a time. State is in
  Postgres (`pipeline_schedules`, `pipeline_backfills`, new columns on `pipeline_runs`), so it
  survives restarts.
- Cron parsing is our own ~150-line, dependency-free module (`pipelines/cron.py`) with time-zone and
  DST handling, covered by unit tests. `croniter` was considered; its maintenance status changed in
  2024–2025 and we need only five-field expressions.
- Semantics: missed fire times are coalesced (fire once, then compute from now); a schedule never
  overlaps itself (busy ticks increment `skipped_count`); retries are new runs linked by `retry_of`
  with exponential back-off capped at one hour; backfill windows run sequentially because pipelines
  are incremental and share target tables.
- ~~The full profile (M2, next step) runs the same pipeline plugins as Dagster assets/jobs; there,
  Dagster owns schedules, sensors and backfills and the built-in scheduler is disabled
  (`OLH_SCHEDULER_ENABLED=false`).~~ Superseded by ADR-0017: the full profile runs the same plugins
  as Dagster jobs, but this scheduler stays the trigger authority in both profiles; only dispatch
  changes (`OLH_EXECUTOR=dagster`).

## Consequences
- One API process per deployment: dispatch is de-duplicated in-process. Horizontal API scaling needs
  the full profile (or a later move to row-locking dispatch).
- Running runs cannot be interrupted yet; cancellation applies to queued runs only.
- Event sensors are not part of the lite scheduler yet; ADR-0017 keeps one trigger authority, so they
  will create control-plane runs whether they are built here or as Dagster sensors.
- Update (2026-10-11, ADR-0017): in the full profile this scheduler also reconciles runs launched on
  Dagster with Dagster's run status on every tick, and runs execute on Dagster instead of the API's
  thread pool. Schedules, retries, backfills and cancellation behave identically in both profiles
  (the same e2e suite passes against both).
