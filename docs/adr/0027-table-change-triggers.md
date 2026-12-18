# 0027. Table-change triggers: run a pipeline when an upstream table gets new data

- Status: Accepted
- Date: 2026-12-13
- Refines: ADR-0015 / ADR-0017 (built-in scheduler is the trigger authority), ADR-0026 (SQL models)

## Context
M2 lists event sensors for upstream table commits. With SQL models (ADR-0026) the common need is "rebuild these
models when Silver changes" rather than "every hour". Managed lakehouse platforms offer table-update triggers for jobs; Dagster
has asset sensors, but Dagster only runs in the full profile and is not the trigger authority (ADR-0017).

## Decision
1. **A schedule has a trigger type.** `cron` (unchanged) or `table`: `watch_tables` lists up to 20 `ns.table`
   identifiers, and `cron` is empty. Create with exactly one of `cron` or `watch_tables`; the type cannot change
   later (create a new schedule). Same RBAC and audit as cron schedules (engineers create and edit).
2. **Polling the catalog**, not catalog events: Polaris 1.8 has no commit notifications we can subscribe to. The
   built-in scheduler checks every `OLH_SENSOR_INTERVAL_S` (default 30 s) and loads each watched table once per
   check through the *reader* catalog (metadata only). This works for writes from every engine (DuckDB, Trino,
   Spark, pyiceberg pipelines) because it only compares current snapshot ids.
3. **Semantics.** The first check stores a baseline and does not fire. Afterwards a schedule fires once when any
   watched table's current snapshot differs from the stored one (several commits between checks coalesce into one
   run). A table that does not exist yet is recorded as missing and fires when it appears with data.
4. **No loops.** A snapshot whose summary carries `olh.run_id` of a run of the same schedule is ignored, so a
   pipeline that writes a table it watches (for example a SQL-models project watching its own outputs) does not
   re-trigger itself.
5. **No overlap.** While a run of the schedule is queued or running, state is not advanced; changes seen in that
   time fire one run after it finishes. Runs record `trigger="table"` and `triggered_by="table:<schedule>"`.
6. **Outages.** If the catalog cannot be read, the check is skipped and state kept.

## Consequences
- Latency is up to one sensor interval plus a scheduler tick. Large numbers of watched tables cost one metadata
  load each per interval; the 20-table limit per schedule keeps that bounded.
- If the schedule's own run and an external writer commit to the same watched table while the run is active and
  the run commits last, the external change is not seen as a separate change (the current snapshot is the run's).
- File-arrival sensors for the landing zone remain to do.
