# 0033. Feature views and point-in-time training sets

- Status: Accepted
- Date: 2026-12-14
- Refines: ADR-0022 (machine learning)

## Context
M4 lists a feature pipeline framework with point-in-time retrieval. ADR-0022 shipped a point-in-time join helper
(`openlakehouse_ml.features.point_in_time_join`, with leakage tests) and `train_tabular`, which trains on one
feature table. Real models combine features from several tables that update at different times (daily prices
published the next morning, fundamentals published irregularly). Joining them by hand on the label date is the
most common way to leak future information into a model.

## Decision
1. **Feature views are metadata, not copies.** A feature view names an existing Iceberg table, its entity column,
   its event-time column (date or timestamp), a list of numeric feature columns, `availability_lag_s` (delay before
   a value can be used) and an optional `ttl_s` (how long it stays valid). Stored in the control-plane database
   (`feature_views`), managed at `/api/features/views` (viewer reads, engineer writes, audited) and on the
   Features page. A definition is checked against the table's current schema with the caller's own catalog access;
   label-like columns (`target_*`, `label_*`, `y_*`), the entity and the time column can never be features.
2. **Training sets are built by a pipeline.** `build_training_set` takes a label table (the *spine*: entity, time
   and `target_*`/`label_*`/`y_*` label columns) and a list of views, and attaches to every label row each view's
   newest row with `event_time + availability_lag <= label time` (and within `ttl`), through the existing helper.
   Columns are `<view>__<feature>` plus `<view>__as_of`. It writes `gld_ml.training_<name>` (overwrite; earlier
   builds stay reachable by time travel), records the definition in the table properties and the snapshot id of
   every table it read in the snapshot summary, checks on its own output that no used value was unavailable at
   its label time, and reports per-view coverage. Being a pipeline, it gets schedules, retries, lineage, Dagster
   and run logs unchanged.
3. **`train_tabular` is unchanged.** A training set is an ordinary feature table: its features are the numeric
   non-label columns, so the views' features are selected and the labels and `__as_of` timestamps are not.
4. **Point lookups for debugging, not serving.** `GET /api/features/views/{name}/values?entity=&as_of=` (analyst+,
   own read access, audited) applies the same availability rule to one entity. There was no online store until ADR-0258: low-latency
   serving is a follow-up with model serving.

## Consequences
- Leakage-safe multi-source training data without new services or dependencies.
- A training set is materialized; it is as fresh as its last build (schedule `build_training_set` or trigger it on
  table changes, ADR-0027). Views read whole source snapshots into memory, like `train_tabular` (fine to millions
  of rows on one host).
- Tests: `packages/ml/tests/test_training_sets.py` (hand-computed as-of values with lag and TTL, a deliberately leaky
  view, rebuilds, validation, train on a training set), `apps/api/tests/test_features.py` (roles, checks, audit,
  lookup), `tests/e2e/test_20_features.py` (row-by-row check against an independent SQL as-of join on the live
  stack), `tests/browser/test_features.py`, `apps/web/src/pages/Features.test.tsx`.
