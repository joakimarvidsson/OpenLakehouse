#!/bin/sh
# Starts the MLflow server from environment variables only, so no secret appears on a command line:
#   MLFLOW_BACKEND_STORE_URI      postgresql+psycopg://user:pass@postgres:5432/mlflow
#   MLFLOW_ARTIFACTS_DESTINATION  s3://<bucket>/mlflow (written with the prefix-scoped RustFS identity in
#                                 AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY, endpoint MLFLOW_S3_ENDPOINT_URL)
#   MLFLOW_STATIC_PREFIX          /mlflow (UI and REST API under /mlflow/)
#   OLH_MLFLOW_WORKERS            uvicorn workers (default 2)
set -eu
: "${MLFLOW_BACKEND_STORE_URI:?MLFLOW_BACKEND_STORE_URI is required}"
: "${MLFLOW_ARTIFACTS_DESTINATION:?MLFLOW_ARTIFACTS_DESTINATION is required}"
exec mlflow server \
  --host 0.0.0.0 --port 5000 \
  --workers "${OLH_MLFLOW_WORKERS:-2}" \
  --serve-artifacts \
  --x-frame-options DENY
