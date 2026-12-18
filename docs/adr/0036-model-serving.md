# 0036. Online model serving from the registry

- Status: Accepted
- Date: 2026-12-14
- Refines: ADR-0022 (MLflow, batch inference), ADR-0033 (feature views), ADR-0035 (per-user principals)

## Context
Registered models could only score data in batch (`batch_inference` writes `gld_ml.predictions_<model>`).
Applications and analysts had no way to ask "what does the champion predict for this row now?" without running a
pipeline. Managed platforms offer model serving endpoints for this. A separate serving cluster is out of scope for a
single-host, CPU-first platform; what is needed is a low-latency request path that gives exactly the same numbers as
batch inference.

## Decision
1. **Endpoint.** `POST /api/ml/models/{name}/predict` (analyst and above) scores a registered model by `version`
   or `alias` (default `champion`; not both). The response names the model version actually used, its run id, the
   feature columns, the predictions and the inference time.
2. **Two input modes.** `instances` (up to 1000 rows of feature values; missing values become NaN like in batch
   scoring; non-numbers, booleans and infinities are refused) or `lookup` (`entities` and optional `as_of`): the
   newest row per entity at or before `as_of` is read from the model's recorded feature table (`olh.feature_table`
   tag) through DuckDB **as the caller** (ADR-0035), so a caller only gets predictions on data they may read.
3. **Same code path as batch.** Models are loaded as MLflow pyfunc with the input signature recorded at training;
   columns are ordered by the signature, so an online prediction equals the batch prediction for the same row
   (tested end to end).
4. **In the API process.** Loaded models are cached per (name, version) with an LRU of 4; aliases are re-resolved
   every 30 s, so a promotion takes effect without a restart. Every call is audited as `ml.predict`
   (allowed, denied, failed) without feature values.
5. **Web.** The Models page has a "Try a model" card that sends instances or an entity lookup.

## Alternatives considered
- **`mlflow models serve` containers per model**: one container per model on a single host, extra ports and auth to
  wire, and no per-user data access for lookups. Can be added later for heavy models.
- **KServe / Seldon / BentoML**: require Kubernetes or a separate runtime; out of proportion for the target scale.
- **Online feature store (Redis/Feast)**: lookups read Iceberg through DuckDB instead; latency is tens of
  milliseconds, enough for interactive use. A key-value store remains a follow-up.

## Consequences
- Large models occupy API memory; the LRU bounds this to 4 models. GPU serving is not covered.
- Lookup latency depends on the size of the feature table (no index); fine for curated Gold tables.
