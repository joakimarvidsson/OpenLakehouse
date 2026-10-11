# 0017. Dagster executes pipeline runs in the full profile; the control plane stays run of record and trigger authority

- Status: Accepted
- Date: 2026-10-11
- Refines: ADR-0007 (Dagster), ADR-0013 (lite executor), ADR-0015 (lite scheduler), ADR-0012 (lineage)

## Context
ADR-0007 picked Dagster for orchestration and ADR-0015 built a small scheduler for the lite profile,
saying the full profile would hand schedules, sensors and backfills to Dagster and disable the
built-in scheduler. By the time the full profile was built, the control plane already owned a
complete orchestration surface: runs, steps, logs, quality results, lineage, cron schedules with
time zones, retries with back-off, backfills, cancellation, RBAC, audit, a UI, and e2e tests for
all of it. Moving any of that into Dagster would give two behaviours (one per profile) for the same
API and UI, and Dagster OSS has no RBAC (ADR-0007), so authorization would still live here.

What the full profile needs from Dagster is execution: pipeline work out of the API process, a
run queue with a concurrency limit, run monitoring, and an operator UI showing each run's step graph
and events.

## Decision
1. **Execution backend switch** `OLH_EXECUTOR=inprocess|dagster` (default `inprocess`).
   `./olh up --profile full` sets `dagster`. With `dagster`, `PipelineRunner.dispatch` launches the
   pipeline's Dagster job over GraphQL (`launchRun`) with the control-plane run id in the run config,
   instead of using the API's thread pool.
2. **The control plane stays the run of record.** `pipeline_runs`, steps, logs, quality results,
   lineage edges and OpenLineage events are written to the control-plane database by both backends.
   The Dagster run id is stored on the run (`external_run_id`, nullable) and returned with a link
   (`external_url`).
3. **One step loop.** `openlakehouse.pipelines.execution.RunExecution` holds the claim, per-step
   bookkeeping, success and failure-with-retry logic. The in-process executor calls `execute()`;
   the Dagster job calls `claim()`, `run_step()` and `succeed()`/`fail()` from its ops. A Dagster job
   is `olh_claim → <step 1> → … → olh_finish`, one op per plugin step, run sequentially in one
   process (`in_process_executor`, `mem_io_manager`).
4. **Atomic claim.** The job's first op moves the run `queued → running` with the same conditional
   update as the in-process executor, and records Dagster's run id. A run that is not queued
   (cancelled, already claimed, finished) is refused: the Dagster run fails and nothing executes.
5. **The built-in scheduler stays the trigger authority in both profiles.** Cron schedules, retries
   (new linked runs with back-off), backfills (sequential windows) and cancellation behave the same;
   only dispatch differs. Dagster's schedules, sensors and backfills are **not** used.
6. **Reconciliation instead of blind failure.** With the Dagster executor, runs still `queued`
   (launched) or `running` are compared with Dagster's run status at API start and on every
   scheduler tick: if Dagster finished the run (SUCCESS/FAILURE/CANCELED) without the control plane
   recording a result, the run is failed and its retry policy applies; a launched run Dagster does not
   know is launched again; in-progress runs are left alone. Cancelling a launched run also terminates
   the Dagster run.
7. **Deployment.** `packages/orchestration-dagster` is a uv workspace member and part of the API
   image, so the Dagster containers (`dagster-code` gRPC code location, `dagster-webserver`,
   `dagster-daemon`) run the API image with identical plugins. Runs execute as subprocesses of the
   code server (`DefaultRunLauncher`); the daemon dequeues them (`QueuedRunCoordinator`,
   `max_concurrent_runs = OLH_MAX_CONCURRENT_RUNS`) and monitors run workers. Dagster storage is the
   `dagster` database on the platform Postgres. All of this is under `profiles: [full]`.
8. **Lineage export (ADR-0012).** When `OLH_OPENLINEAGE_URL` is set, every OpenLineage event the
   runner stores is also POSTed there (HTTP transport, timeout `OLH_OPENLINEAGE_TIMEOUT_S`). Failures
   are logged on the run as warnings and never fail it. The full profile points it at Marquez
   0.51.1 (`marquez` database on the platform Postgres) and adds `marquez-web`. Each step is an
   OpenLineage job `<pipeline>.<step>` with its own run id and a parent-run facet for the pipeline run.

## Consequences
- Same API, UI, schedules, retries and backfills in both profiles; the existing e2e suites pass
  unchanged against either. `tests/e2e/test_06_full_profile.py` checks Dagster's and Marquez's own APIs.
- Pipeline work leaves the API process in the full profile; the run queue and run monitoring come from
  Dagster, and operators get Dagster's UI (behind the same reverse-proxy rule as the rest: it has no
  auth; bound to `OLH_BIND`).
- Dagster sees each run as a job run, not as asset materializations; asset lineage in Dagster's UI is
  not populated. Lineage of record is OpenLineage (control plane + Marquez).
- One API process per deployment is still assumed (dispatch de-duplication is in-process); the
  claim makes a duplicate launch harmless.
- The API image grows by Dagster and its dependencies (~160 MB: 1.17 GB → 1.33 GB unpacked) even in the lite profile; the lite
  profile never imports them.
- Event sensors (new files in the landing zone, upstream Iceberg commits) are the next step. They will
  be built either as control-plane triggers or as Dagster sensors that create control-plane runs,
  so the trigger authority stays single.

## Alternatives
- **Dagster owns schedules/sensors/backfills in the full profile** (ADR-0015's original plan):
  two orchestration behaviours behind one API, re-implementation of retries/back-off/backfill
  semantics in Dagster terms, and RBAC still in the control plane. Rejected for now.
- **One Dagster op running the whole pipeline**: simpler, but Dagster's UI would show no step graph
  or per-step failure. Rejected.
- **Assets instead of ops**: a better fit for Dagster's model, but plugin steps write several tables
  and may skip work (watermarks), which does not map cleanly to one asset per step yet. Revisit with
  event sensors.
- **Dagster in the API process (`python_module` workspace)**: fewer containers, but pipeline work
  would still run next to request handling. Rejected.
