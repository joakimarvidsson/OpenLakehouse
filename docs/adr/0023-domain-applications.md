# 0023. Domain applications: Numerai Classic on synthetic data, submissions refused by default

- Status: Accepted; ADR-0119 replaces the made-up rows of points 2 and 3 with Numerai's own data
- Date: 2026-10-20
- Refines: ADR-0013 (pipeline plugins), ADR-0011 (Pandera contracts), ADR-0022 (training and batch inference),
  ADR-0014 (catalog-enforced access). Financial safety gates in `ACCEPTANCE.md` apply from this milestone.

## Context
M5 asks for domain applications: Numerai Classic first, then Signals, Crypto and markets research. Three constraints
override everything else (`AGENTS.md`, ROADMAP):

- No real Numerai data, no real credentials and no real financial or trading data in the repository, in tests or in
  this environment.
- Submissions to Numerai (or any prediction service) are disabled by default, and no real submission path runs here.
- No trading, order placement, wallet or fund movement. Crypto and Signals are research and analytics only.

The markets reference pipeline (`domains/markets`) and the M4 ML pipelines already show how a domain plugs in:
a package registers pipelines through the `openlakehouse.pipelines` entry-point group, the medallion writes
Bronze/Silver/Gold Iceberg tables with Pandera contracts, and training and scoring go through `train_tabular` and
`batch_inference`.

## Decision
1. **Plugin shape is the same as markets.** `domains/numerai` (`openlakehouse-numerai`) registers two pipelines:
   `numerai_medallion` and `numerai_submit`, both with `domain="numerai"`. Tables live in `brz_numerai`,
   `slv_numerai` and `gld_numerai`. Nothing in the web UI changed: the Pipelines page shows the domain chip, the Data
   Explorer lists the namespaces and the Models page lists the models.
2. **Synthetic Numerai-shaped data only.** `openlakehouse_numerai.synthetic` generates `id`, `era` (four-digit
   string), `data_type` (`train`/`validation`/`live`), `feature_*` on the 0.25 grid in [0, 1] and a rank `target` on
   the same grid (null on live eras). It is deterministic, can inject bad rows (duplicates, out-of-range features,
   null era, unknown data type, missing label) and has a committed sample with a generator script
   (`domains/numerai/fixtures/`), checked byte-for-byte by a unit test. Live ingestion with user-supplied credentials
   through the connector credential store is **not implemented** (planned, see Consequences).
3. **Medallion.** Bronze appends the batch with ingestion metadata. Silver classifies each row with the first failing
   rule (missing id, invalid era, unknown data type, feature missing or outside [0, 1], target outside [0, 1], missing
   label on a labelled row, target on a live row), quarantines rejects, keeps the latest copy of each `(id, era)` and
   upserts with an incremental watermark. Silver is checked by a Pandera contract (blocking). Gold replaces every
   feature with its **per-era percent rank** (each era is ranked only against itself, so no feature depends on other
   eras) and keeps the label. Gold is written only after its contract passes.
4. **Training and scoring reuse M4.** Models are trained with `train_tabular` on
   `gld_numerai.fct_tournament_features` with `target="target"`, `time_column="era"`, `entity_column="id"` and an
   embargo that covers the label horizon. Predictions come from `batch_inference` into `gld_ml.predictions_<model>`,
   including the unlabelled live eras. The label is excluded from features by name (`select_feature_columns`).
5. **Submission gate.** `numerai_submit` refuses on every path. `OLH_NUMERAI_SUBMISSIONS_ENABLED` defaults to off
   (`Settings.numerai_submissions_enabled = False`). When the flag is on the step still refuses, because **this
   release contains no upload client**; adding one needs its own ADR, credential handling, rate and idempotence rules
   and a kill switch. A refused attempt is a failed pipeline run with the reason in its error, and the existing
   `pipeline.run` audit entry records who tried. Starting it is engineer-only, and malformed model names are refused
   with 422 before a run is queued. No network call exists in the submission module.
6. **Other domains are follow-ups.** Signals, Crypto (analytics only) and markets research beyond the reference
   pipeline are not started in M5. Their capability rows are `planned`, and each will use the same plugin shape. Crypto
   work will never include order placement or wallet access.

## Alternatives considered
- **A Numerai-specific training pipeline.** Rejected: it would duplicate the M4 training, metrics, lineage and
  registry code. The Numerai pipeline only prepares the table and sets parameters.
- **Enabling submissions by configuration with an upload client.** Rejected for M5. An upload path would send
  predictions to an external service from the platform, which needs credentials handling, idempotence and review
  that this milestone does not provide.
- **Refusing submissions only at submit time (422) with no run.** Rejected in favour of a failed run, so every
  attempt, including a refused one, appears in run history and the audit trail.
- **Using the Numerai client library for live data.** Deferred. It would add a third-party client and Numerai terms of
  use to a path that must stay credential-gated. See `docs/research/licensing.md`.

## Consequences
- Positive: a second domain runs through the same pipeline, scheduling, quality, lineage, ML and UI paths with no
  control-plane change beyond one setting and four capability rows. The submission refusal is tested in both the
  flag-off and flag-on states.
- Negative and limits: the synthetic label is an arbitrary rank function of a few features, so metrics show the
  pipeline works, not forecasting skill. Feature count changes evolve the Bronze and Silver tables additively, and a
  Silver row without a feature the current run expects is rejected. The medallion rebuilds Gold from all of Silver
  (no incremental Gold). Numerai's tournament rules, round scheduling and live data are not modelled.
- Follow-up before live use: a credential-gated Numerai ingestion connector using the connector credential store
  (write-only secrets, audited), a separate ADR for any submission client, and counsel review of the Numerai terms.
