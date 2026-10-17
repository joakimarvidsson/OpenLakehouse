-- Separate databases per component on the shared metadata Postgres.
-- The control-plane database (openlakehouse) is created by POSTGRES_DB.
-- This script only runs on a fresh volume; the `db-init` service creates the mlflow,
-- dagster/marquez databases idempotently on existing deployments (see docker-compose.yml).
CREATE DATABASE polaris;
CREATE DATABASE dagster;  -- full profile: Dagster instance storage (ADR-0017)
CREATE DATABASE marquez;  -- full profile: Marquez lineage store (ADR-0012)
CREATE DATABASE mlflow;   -- MLflow tracking + model registry (ADR-0022)
\connect polaris
-- Polaris >= 1.8 resolves its tables via the JDBC `currentSchema` property.
CREATE SCHEMA IF NOT EXISTS polaris_schema;
