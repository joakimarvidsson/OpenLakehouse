"""Response models shared by routers (the API contract; see /api/openapi.json)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel

from .db import PipelineRun, QueryHistory, User
from .pipelines.dagster_client import external_url


class UserOut(BaseModel):
    id: str
    username: str
    display_name: str
    role: str
    disabled: bool
    created_at: datetime
    auth_source: str = "local"
    last_login_at: datetime | None = None


def user_out(u: User) -> UserOut:
    return UserOut(
        id=u.id,
        username=u.username,
        display_name=u.display_name or u.username,
        role=u.role,
        disabled=u.disabled,
        created_at=u.created_at,
        auth_source=u.auth_source or "local",
        last_login_at=u.last_login_at,
    )


class StepOut(BaseModel):
    name: str
    status: str
    started_at: datetime | None
    finished_at: datetime | None
    rows_in: int | None
    rows_out: int | None
    snapshot_id: str | None
    message: str | None


class ExplanationOut(BaseModel):
    """Why the run failed, according to the assistant (ADR-0071). A model wrote it: it can be wrong."""

    text: str
    model: str | None
    same_as: str | None = None
    created_at: datetime


class FailingPipeline(BaseModel):
    """A pipeline whose latest finished run failed (ADR-0072)."""

    pipeline: str
    environment: str
    run_id: str
    error: str | None
    failed_at: datetime
    since: datetime  # the first failure after the last success
    failed_runs: int
    explanation: str | None = None  # written by the assistant (ADR-0071)


class RunOut(BaseModel):
    id: str
    pipeline: str
    status: str
    params: dict[str, Any]
    triggered_by: str
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    error: str | None
    trigger: str = "manual"
    attempt: int = 1
    max_retries: int = 0
    retry_of: str | None = None
    not_before: datetime | None = None
    schedule_id: str | None = None
    backfill_id: str | None = None
    backfill_index: int | None = None
    executor: str | None = None
    external_run_id: str | None = None
    external_url: str | None = None
    environment: str = "prod"
    steps: list[StepOut]
    explanation: ExplanationOut | None = None  # only for a single run


def run_out(r: PipelineRun) -> RunOut:
    return RunOut(
        id=r.id,
        pipeline=r.pipeline,
        status=r.status,
        params=r.params,
        triggered_by=r.triggered_by,
        created_at=r.created_at,
        started_at=r.started_at,
        finished_at=r.finished_at,
        error=r.error,
        trigger=r.trigger,
        attempt=r.attempt,
        max_retries=r.max_retries,
        retry_of=r.retry_of,
        not_before=r.not_before,
        schedule_id=r.schedule_id,
        backfill_id=r.backfill_id,
        backfill_index=r.backfill_index,
        executor=r.executor,
        external_run_id=r.external_run_id,
        external_url=external_url(r.external_run_id),
        environment=r.environment or "prod",
        steps=[
            StepOut(
                name=s.name,
                status=s.status,
                started_at=s.started_at,
                finished_at=s.finished_at,
                rows_in=s.rows_in,
                rows_out=s.rows_out,
                snapshot_id=s.snapshot_id,
                message=s.message,
            )
            for s in r.steps
        ],
    )


class QueryHistoryOut(BaseModel):
    id: str
    sql: str
    status: str
    engine: str
    elapsed_ms: int | None
    row_count: int | None
    error: str | None
    username: str
    started_at: datetime


def history_out(q: QueryHistory) -> QueryHistoryOut:
    return QueryHistoryOut(
        id=q.id,
        sql=q.sql,
        status=q.status,
        engine=q.engine,
        elapsed_ms=q.elapsed_ms,
        row_count=q.row_count,
        error=q.error,
        username=q.username,
        started_at=q.started_at,
    )


class Column(BaseModel):
    name: str
    type: str


class ResultSet(BaseModel):
    columns: list[Column]
    rows: list[list[Any]]
    row_count: int


class LineageNode(BaseModel):
    id: str
    label: str
    kind: str
    layer: str | None = None


class LineageEdgeOut(BaseModel):
    source: str
    target: str
    pipeline: str
    run_id: str


class LineageGraph(BaseModel):
    nodes: list[LineageNode]
    edges: list[LineageEdgeOut]
