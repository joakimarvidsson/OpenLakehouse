# 0038. OpenTelemetry tracing

- Status: Accepted
- Date: 2026-12-14
- Refines: ADR-0028 (metrics)

## Context
Metrics (ADR-0028) say that something is slow or failing, not where. A request in OpenLakehouse crosses the API,
DuckDB, Polaris, MLflow and, in the full profile, Dagster run workers. Managed platforms expose query profiles and job run
timelines; operators of a self-hosted platform expect OpenTelemetry so they can use whatever backend they run.

## Decision
1. **OpenTelemetry SDK 1.46.1 in the API image, off by default.** `OLH_OTEL_ENDPOINT` (OTLP/HTTP base URL) turns it
   on; `OLH_OTEL_SAMPLE_RATIO` (default 1.0, parent-based) and `OLH_OTEL_SERVICE_NAME` tune it. Without the setting
   no provider is installed and the instrumentation costs nothing.
2. **What is traced.** Every API request except health and metrics (FastAPI instrumentation; the span is named by
   the route template), outgoing HTTP from httpx and requests (Polaris through pyiceberg, MLflow, the assistant
   model) with W3C trace context propagated, every DuckDB statement (`duckdb <type>`), and every pipeline run
   (`pipeline <name>`) with one child span per step, both in the API process and in Dagster run workers.
3. **What a span may carry.** Route templates, ids (`enduser.id` is the user id, run and query ids), the effective
   role, pipeline and step names, environment, statement type, row counts and outcomes. Never SQL text, bound
   parameters, rows, query strings, user names, e-mail addresses or secrets. A unit test and an end-to-end test
   check that a literal from a query does not appear in its trace.
4. **Polaris joins the trace.** Its built-in Quarkus OpenTelemetry exporter is turned on with the same switch, so a
   Data Explorer request shows the API span and the Polaris spans it caused in one trace.
5. **Opt-in Jaeger 2.23.0** (Apache-2.0) in the `tracing` compose profile, enabled by `./olh tracing enable`:
   in-memory storage, UI on `OLH_BIND:OLH_JAEGER_PORT` (16686). Any other OTLP backend works by setting
   `OLH_OTEL_ENDPOINT` instead.

## Alternatives considered
- **Grafana Tempo**: AGPL-3.0, which this project does not bundle (licensing policy).
- **Zipkin**: no native OTLP ingest without a collector.
- **An OpenTelemetry Collector in front of Jaeger**: one more service for no gain at this scale; operators who need
  routing or tail sampling can point `OLH_OTEL_ENDPOINT` at their own collector.
- **Record SQL text** (as many APM agents do): rejected, statements can carry personal data in literals.

## Consequences
- The bundled Jaeger keeps traces in memory only and has no login; it is bound to localhost by default. For a
  shared deployment, send traces to an existing, access-controlled backend.
- DuckDB's own catalog calls (its Iceberg extension) do not propagate trace context; pyiceberg calls do.
