"""Capability registry: what this build actually does. Drives UI gating and the parity matrix.

Status values: implemented (and covered by automated tests), partial, planned, unsupported.
Only mark something ``implemented`` when a test exercises it.
"""

from __future__ import annotations

from typing import Any


def _c(area: str, feature: str, status: str, milestone: str, note: str = "") -> dict[str, Any]:
    return {"area": area, "feature": feature, "status": status, "milestone": milestone, "note": note}


CAPABILITIES: list[dict[str, Any]] = [
    _c("lakehouse", "Iceberg tables in a Polaris REST catalog on S3 (RustFS)", "implemented", "M1"),
    _c("lakehouse", "Snapshots and time travel", "implemented", "M1"),
    _c("lakehouse", "Bronze/Silver/Gold namespaces", "implemented", "M1"),
    _c("lakehouse", "Schema evolution (additive)", "partial", "M1", "Additive columns via pipelines"),
    _c("lakehouse", "Table maintenance (compaction, snapshot expiry)", "planned", "M3"),
    _c("sql", "Interactive SQL on DuckDB", "implemented", "M1"),
    _c("sql", "Query history, saved queries, CSV/Parquet export, cancellation", "implemented", "M1"),
    _c("sql", "Trino distributed SQL", "planned", "M3"),
    _c("sql", "Spark", "planned", "M3"),
    _c("explorer", "Catalog browser, schema, preview, profile, snapshots", "implemented", "M1"),
    _c(
        "explorer",
        "Table lineage (pipeline-recorded) and OpenLineage events",
        "partial",
        "M2",
        "Recorded by built-in pipelines; no external OpenLineage backend yet",
    ),
    _c("explorer", "Data quality results (Pandera contracts + built-in checks)", "implemented", "M2"),
    _c("pipelines", "Pipeline runs, steps, logs, history", "implemented", "M1"),
    _c("pipelines", "Incremental processing with watermarks", "implemented", "M1"),
    _c(
        "pipelines",
        "Cron schedules, backfills, retries with back-off, cancellation of queued runs",
        "implemented",
        "M2",
        "Lite scheduler; Dagster in the full profile is planned",
    ),
    _c("pipelines", "Event sensors (new files, upstream table commits)", "planned", "M2"),
    _c(
        "pipelines",
        "Ingestion connectors (SQL, REST, files)",
        "implemented",
        "M2",
        "ingest_sql (PostgreSQL/MySQL), ingest_rest (paginated JSON APIs), ingest_file (CSV/JSON/Parquet from "
        "landing zone, S3, HTTP) into Bronze; encrypted connection secrets. MySQL covered by unit tests only",
    ),
    _c("pipelines", "Change data capture (Debezium) and streaming ingestion", "planned", "M2"),
    _c("workspace", "Projects", "implemented", "M1"),
    _c("workspace", "Notebooks (Marimo / JupyterLab)", "planned", "M3"),
    _c("workspace", "Files and Git-connected projects", "planned", "M3"),
    _c("dashboards", "Dashboards and visualisations", "planned", "M3"),
    _c("ml", "Experiment tracking and model registry (MLflow)", "planned", "M4"),
    _c("ml", "Feature pipelines, training, batch inference", "planned", "M4"),
    _c("compute", "Host CPU/memory/disk/GPU reporting, run queue", "implemented", "M1"),
    _c("compute", "Additional worker nodes", "planned", "M6"),
    _c("security", "Local users, argon2 password hashing, JWT sessions", "implemented", "M1"),
    _c("security", "Role-based access control in the API", "implemented", "M1"),
    _c("security", "Catalog-enforced read/write separation (Polaris principals)", "implemented", "M1"),
    _c("security", "Audit log", "implemented", "M1"),
    _c("security", "OIDC single sign-on (Keycloak)", "planned", "M6"),
    _c(
        "security",
        "Row-level security / column masking",
        "unsupported",
        "-",
        "Not enforceable consistently across engines yet; do not rely on UI hiding",
    ),
    _c("ops", "One-command deploy, health checks, persistent volumes", "implemented", "M1"),
    _c("ops", "Backup and restore", "implemented", "M1", "Isolated restore verified by scripts/acceptance.sh"),
    _c("ops", "Prometheus / Grafana monitoring", "planned", "M6"),
    _c("ai", "MCP server and AI-assisted SQL", "planned", "M7"),
]
