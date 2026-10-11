# 0008. MLflow for experiment tracking and model registry

- Status: Accepted
- Date: 2026-10-11

## Context
Databricks parity requires experiment tracking, a model registry, and (increasingly) GenAI tracing and evaluation. See [component-matrix §6](../research/component-matrix.md#6-ml--ai).

## Decision
**MLflow 3.17.x** (Apache-2.0; 3.17.0 on 2026-10-07):
- The backend store is Postgres. Artifacts go to RustFS at `s3://mlflow/` with `--serve-artifacts` enabled, so clients do not need S3 keys.
- It sits behind the reverse proxy with Keycloak SSO. MLflow's own auth features are used only if they prove to support OIDC (**unverified**).
- Training data is read from Iceberg through DuckDB, pyiceberg or Spark. The Iceberg snapshot ID is logged as an MLflow run parameter or dataset input, for reproducibility.
- Model serving in v1 is `mlflow models serve` containers, launched by Dagster or manually. Ollama, llama.cpp or vLLM serve LLMs separately (optional AI profile).

## Consequences
- The de facto standard, with broad framework autologging. MLflow is Databricks-led, but Apache-2.0.
- No feature store in v1. Feast 0.66 is deferred because it is pre-1.0 and its Iceberg offline store maturity is unverified.

## Alternatives
- Aim, ClearML, W&B (proprietary SaaS), Kubeflow (K8s-only). None of them matches MLflow's ecosystem plus registry for a Compose-first deployment.
