"""Prometheus metrics (ADR-0028): ``GET /api/metrics`` in the Prometheus text format.

Two kinds of series:

* **Process counters and histograms** updated as things happen in this API process: HTTP requests by route
  template, method and status class (``olh_http_requests_total``, ``olh_http_request_duration_seconds``) and SQL
  statements by engine and outcome (``olh_sql_queries_total``, ``olh_sql_query_duration_seconds``).
* **Platform gauges** read from the control-plane database at scrape time (so they are correct across restarts
  and in the full profile, where Dagster executes runs): runs by pipeline and status, queue depth, the age of the
  oldest queued run, the last finished run per pipeline (status, duration, end time), schedules by trigger type,
  data-quality failures in the last 24 h, the scheduler's liveness and last tick.

Labels never contain user input other than pipeline names, which are installed plugin names; route labels are
templates (``/api/pipelines/runs/{run_id}``), never raw paths, so cardinality stays bounded.

Access: a bearer equal to ``OLH_METRICS_TOKEN`` (for Prometheus; compared in constant time) or an admin user or
admin-capped API token. Everything else gets 401/403. Metrics contain no secrets or data values.
"""

from __future__ import annotations

import hmac
import logging
import time
from datetime import timedelta
from typing import Any

from prometheus_client import CollectorRegistry, Counter, Histogram
from prometheus_client.core import GaugeMetricFamily
from prometheus_client.exposition import generate_latest
from prometheus_client.registry import Collector

log = logging.getLogger(__name__)

REGISTRY = CollectorRegistry(auto_describe=False)

HTTP_REQUESTS = Counter(
    "olh_http_requests",
    "HTTP requests handled by the API, by route template, method and status class",
    ["route", "method", "status"],
    registry=REGISTRY,
)
HTTP_DURATION = Histogram(
    "olh_http_request_duration_seconds",
    "API request latency by route template",
    ["route", "method"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60),
    registry=REGISTRY,
)
SQL_QUERIES = Counter(
    "olh_sql_queries",
    "SQL statements run through the SQL service, by engine and outcome",
    ["engine", "outcome"],
    registry=REGISTRY,
)
SQL_DURATION = Histogram(
    "olh_sql_query_duration_seconds",
    "SQL statement latency through the SQL service, by engine",
    ["engine"],
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 300),
    registry=REGISTRY,
)

RUN_STATUSES = ("queued", "running", "succeeded", "failed", "cancelled")


def observe_sql(engine: str, outcome: str, seconds: float) -> None:
    SQL_QUERIES.labels(engine, outcome).inc()
    SQL_DURATION.labels(engine).observe(seconds)


def observe_http(route: str, method: str, status: int, seconds: float) -> None:
    HTTP_REQUESTS.labels(route, method, f"{status // 100}xx").inc()
    HTTP_DURATION.labels(route, method).observe(seconds)


class PlatformCollector(Collector):
    """Gauges computed from the control-plane database on each scrape."""

    def collect(self):  # noqa: C901 — one query per family keeps the scrape cheap and readable
        from sqlalchemy import func, select

        from .db import PipelineRun, QualityResult, Schedule, session_scope, utcnow
        from .pipelines.scheduler import scheduler

        up = GaugeMetricFamily("olh_metrics_db_up", "1 if the control-plane database answered this scrape")
        try:
            with session_scope() as db:
                now = utcnow()
                runs = GaugeMetricFamily(
                    "olh_pipeline_runs",
                    "Pipeline runs in the run history by pipeline and status",
                    labels=["pipeline", "status"],
                )
                for pipeline, status, n in db.execute(
                    select(PipelineRun.pipeline, PipelineRun.status, func.count()).group_by(
                        PipelineRun.pipeline, PipelineRun.status
                    )
                ):
                    runs.add_metric([pipeline, status], n)
                yield runs

                queued = db.scalar(select(func.count()).where(PipelineRun.status == "queued")) or 0
                running = db.scalar(select(func.count()).where(PipelineRun.status == "running")) or 0
                yield GaugeMetricFamily("olh_runs_queued", "Runs waiting to start", value=queued)
                yield GaugeMetricFamily("olh_runs_running", "Runs executing now", value=running)
                oldest = db.scalar(select(func.min(PipelineRun.created_at)).where(PipelineRun.status == "queued"))
                age = (now - _aware(oldest)).total_seconds() if oldest is not None else 0.0
                yield GaugeMetricFamily(
                    "olh_runs_oldest_queued_age_seconds", "Age of the oldest queued run (0 when none)", value=age
                )

                last_status = GaugeMetricFamily(
                    "olh_pipeline_last_run_success",
                    "1 if the last finished run of the pipeline succeeded, 0 if it failed or was cancelled",
                    labels=["pipeline"],
                )
                last_duration = GaugeMetricFamily(
                    "olh_pipeline_last_run_duration_seconds", "Duration of the last finished run", labels=["pipeline"]
                )
                last_end = GaugeMetricFamily(
                    "olh_pipeline_last_run_finished_timestamp_seconds",
                    "Unix time the last run of the pipeline finished",
                    labels=["pipeline"],
                )
                latest = (
                    select(PipelineRun.pipeline, func.max(PipelineRun.finished_at).label("at"))
                    .where(PipelineRun.finished_at.is_not(None))
                    .group_by(PipelineRun.pipeline)
                    .subquery()
                )
                rows = db.execute(
                    select(
                        PipelineRun.pipeline, PipelineRun.status, PipelineRun.started_at, PipelineRun.finished_at
                    ).join(
                        latest, (PipelineRun.pipeline == latest.c.pipeline) & (PipelineRun.finished_at == latest.c.at)
                    )
                ).all()
                seen: set[str] = set()
                for pipeline, status, started, finished in rows:
                    if pipeline in seen:
                        continue
                    seen.add(pipeline)
                    last_status.add_metric([pipeline], 1.0 if status == "succeeded" else 0.0)
                    if started is not None:
                        last_duration.add_metric([pipeline], (_aware(finished) - _aware(started)).total_seconds())
                    last_end.add_metric([pipeline], _aware(finished).timestamp())
                yield last_status
                yield last_duration
                yield last_end

                schedules = GaugeMetricFamily(
                    "olh_schedules", "Schedules by trigger type and enabled state", labels=["trigger", "enabled"]
                )
                for trig, enabled, n in db.execute(
                    select(Schedule.trigger_type, Schedule.enabled, func.count()).group_by(
                        Schedule.trigger_type, Schedule.enabled
                    )
                ):
                    schedules.add_metric([trig or "cron", "true" if enabled else "false"], n)
                yield schedules

                dq = db.scalar(
                    select(func.count()).where(
                        QualityResult.status == "failed", QualityResult.at >= now - timedelta(hours=24)
                    )
                )
                yield GaugeMetricFamily(
                    "olh_quality_failures_24h",
                    "Blocking data-quality checks that failed in the last 24 hours",
                    value=dq or 0,
                )
            up.add_metric([], 1)
        except Exception as e:  # noqa: BLE001 — a scrape must still return process metrics
            log.warning("metrics: control-plane query failed: %s", e)
            up.add_metric([], 0)
        yield up

        sch = scheduler()
        yield GaugeMetricFamily(
            "olh_scheduler_up", "1 if the scheduler thread is alive in this process", value=1 if sch.alive else 0
        )
        if sch.last_tick is not None:
            yield GaugeMetricFamily(
                "olh_scheduler_last_tick_timestamp_seconds",
                "Unix time of the scheduler's last tick",
                value=_aware(sch.last_tick).timestamp(),
            )
        from . import __version__

        info = GaugeMetricFamily("olh_build_info", "Always 1; labels carry the version", labels=["version"])
        info.add_metric([__version__], 1)
        yield info


def _aware(dt: Any):
    from datetime import UTC

    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


REGISTRY.register(PlatformCollector())


def render() -> bytes:
    return generate_latest(REGISTRY)


def token_matches(given: str, expected: str | None) -> bool:
    return bool(expected) and hmac.compare_digest(given.encode(), expected.encode())  # type: ignore[union-attr]


class Timer:
    def __init__(self) -> None:
        self.t0 = time.perf_counter()

    @property
    def elapsed(self) -> float:
        return time.perf_counter() - self.t0
