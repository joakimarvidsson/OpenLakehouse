-- Separate databases per component on the shared metadata Postgres.
-- The control-plane database (openlakehouse) is created by POSTGRES_DB.
CREATE DATABASE polaris;
\connect polaris
-- Polaris >= 1.8 resolves its tables via the JDBC `currentSchema` property.
CREATE SCHEMA IF NOT EXISTS polaris_schema;
