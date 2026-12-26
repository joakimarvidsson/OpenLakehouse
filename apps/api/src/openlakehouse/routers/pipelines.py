from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.orm import Session, selectinload

from .. import loadable, news
from ..config import PROD
from ..db import PipelineRun, RunExplanation, RunLog, get_db, utcnow
from ..pipelines.runner import runner
from ..schemas import ExplanationOut, FailingPipeline, RunOut, run_out
from ..security import Analyst, Engineer, Viewer, audit

router = APIRouter(prefix="/pipelines", tags=["pipelines"])


@router.get("")
def list_pipelines(p: Viewer, db: Annotated[Session, Depends(get_db)]) -> list[dict[str, Any]]:
    out = []
    for pl in runner().pipelines.values():
        last = db.scalar(
            select(PipelineRun)
            .options(selectinload(PipelineRun.steps))
            .where(PipelineRun.pipeline == pl.name)
            .order_by(desc(PipelineRun.created_at))
            .limit(1)
        )
        out.append(
            {
                "name": pl.name,
                "title": pl.title,
                "description": pl.description,
                "domain": pl.domain,
                "steps": [
                    {"name": s.name, "description": s.description, "inputs": s.inputs, "outputs": s.outputs}
                    for s in pl.steps
                ],
                "params": [
                    {"name": x.name, "type": x.type, "default": x.default, "description": x.description}
                    for x in pl.params
                ],
                "last_run": run_out(last) if last else None,
            }
        )
    return out


class RefreshPlan(BaseModel):
    """What ``POST /schedules`` takes, next to the name of the pipeline."""

    name: str
    cron: str
    timezone: str
    params: dict[str, Any]


class RefreshSchedule(BaseModel):
    id: str
    enabled: bool
    next_run_at: datetime | None


class DataSource(BaseModel):
    pipeline: str
    title: str
    description: str
    state: Literal["loaded", "loading", "failed", "not_loaded"]
    blocked: str | None = Field(description="Why a run with the defaults would be refused, such as a missing setting")
    terms: str | None = Field(description="Address of the terms that whoever loads the data agrees to")
    run_id: str | None = Field(description="The latest run")
    loaded_at: datetime | None
    dashboard_template: str | None
    example: str | None = Field(description="A question that the data answers")
    refresh: RefreshPlan | None = Field(description="The schedule that would keep the data up to date (ADR-0129)")
    schedule: RefreshSchedule | None = Field(description="The schedule that the pipeline has")


@router.get("/sources", response_model=list[DataSource])
def data_sources(p: Viewer, db: Annotated[Session, Depends(get_db)]) -> list[dict[str, Any]]:
    """The real data that this installation can load, and what is loaded already (ADR-0128)."""
    return loadable.sources(db)


class NewsItem(BaseModel):
    pipeline: str
    title: str
    value: float
    shown: str = Field(description="The value for people, such as 41.6 trillion USD")
    unit: str
    period: date = Field(description="What the value is about, as in the table")
    when: str = Field(description="The same for people, such as Nov 2026")
    before: float
    change: float
    change_shown: str
    year_before: float | None
    year_before_shown: str | None
    notes: list[str] = Field(description="What stands out, such as: the highest since Mar 2008")
    score: float = Field(description="How unusual it is, from 0 to 1")
    table: str
    summary: str
    recent: list[float] = Field(description="The last 24 values, for a small chart")


@router.get("/news", response_model=list[NewsItem])
def whats_new(
    p: Analyst,
    db: Annotated[Session, Depends(get_db)],
    topic: str = Query("", max_length=200),
    limit: int = Query(8, ge=1, le=50),
) -> list[dict[str, Any]]:
    """The newest values of the numbers that people follow, the most unusual first (ADR-0160). Only from tables that
    the caller may read."""
    from . import catalog

    return news.latest(db, lambda tables: catalog.seen_by(p, PROD, tables), topic, limit)


class RunIn(BaseModel):
    params: dict[str, Any] = Field(default_factory=dict)
    max_retries: int = Field(0, ge=0, le=10)
    retry_delay_s: int = Field(60, ge=0, le=3600)
    environment: str = Field("prod", min_length=1, max_length=16)


@router.post("/{name}/runs", response_model=RunOut, status_code=202)
def start_run(name: str, body: RunIn, p: Engineer, db: Annotated[Session, Depends(get_db)]) -> RunOut:
    try:
        run_id = runner().submit(
            name,
            body.params,
            p.username,
            max_retries=body.max_retries,
            retry_delay_s=body.retry_delay_s,
            environment=body.environment,
        )
    except KeyError:
        raise HTTPException(404, f"Unknown pipeline {name}") from None
    except (ValueError, TypeError) as e:
        raise HTTPException(422, str(e)) from None
    audit("pipeline.run", "allowed", p.username, name, f"run {run_id} env={body.environment} params={body.params}")
    run = db.scalar(select(PipelineRun).options(selectinload(PipelineRun.steps)).where(PipelineRun.id == run_id))
    assert run is not None
    return run_out(run)


@router.get("/runs", response_model=list[RunOut])
def list_runs(
    p: Viewer,
    db: Annotated[Session, Depends(get_db)],
    pipeline: str | None = None,
    limit: int = Query(50, ge=1, le=500),
) -> list[RunOut]:
    q = select(PipelineRun).options(selectinload(PipelineRun.steps)).order_by(desc(PipelineRun.created_at))
    if pipeline:
        q = q.where(PipelineRun.pipeline == pipeline)
    return [run_out(r) for r in db.scalars(q.limit(limit))]


@router.get("/failing", response_model=list[FailingPipeline])
def failing_pipelines(
    p: Viewer, db: Annotated[Session, Depends(get_db)], days: int = Query(30, ge=1, le=365)
) -> list[FailingPipeline]:
    """Pipelines whose latest finished run failed, newest failure first (ADR-0072)."""
    rows = db.execute(
        select(PipelineRun.id, PipelineRun.pipeline, PipelineRun.environment, PipelineRun.status)
        .add_columns(PipelineRun.finished_at)
        .where(
            PipelineRun.status.in_(("succeeded", "failed")), PipelineRun.finished_at >= utcnow() - timedelta(days=days)
        )
        .order_by(desc(PipelineRun.finished_at))
    )
    streaks: dict[tuple[str, str], list[Any]] = {}  # failures since the last success, newest first
    ended = set()
    for r in rows:
        key = (r.pipeline, r.environment or "prod")
        if r.status == "succeeded":
            ended.add(key)
        elif key not in ended:
            streaks.setdefault(key, []).append(r)
    out = []
    for (pipeline, environment), runs in list(streaks.items())[:100]:
        run, e = db.get(PipelineRun, runs[0].id), db.get(RunExplanation, runs[0].id)
        out.append(
            FailingPipeline(
                pipeline=pipeline,
                environment=environment,
                run_id=runs[0].id,
                error=run.error if run else None,
                failed_at=runs[0].finished_at,
                since=runs[-1].finished_at,
                failed_runs=len(runs),
                explanation=e.text if e else None,
            )
        )
    return out


@router.get("/runs/{run_id}", response_model=RunOut)
def get_run(run_id: str, p: Viewer, db: Annotated[Session, Depends(get_db)]) -> RunOut:
    run = db.scalar(select(PipelineRun).options(selectinload(PipelineRun.steps)).where(PipelineRun.id == run_id))
    if run is None:
        raise HTTPException(404, "Run not found")
    out = run_out(run)
    e = db.get(RunExplanation, run_id)
    if e is not None and e.text:
        out.explanation = ExplanationOut(text=e.text, model=e.model, same_as=e.same_as, created_at=e.created_at)
    return out


@router.get("/runs/{run_id}/logs")
def run_logs(
    run_id: str, p: Viewer, db: Annotated[Session, Depends(get_db)], after: int = 0, limit: int = Query(1000, le=5000)
) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(RunLog).where(RunLog.run_id == run_id, RunLog.seq > after).order_by(RunLog.seq).limit(limit)
    )
    return [{"seq": r.seq, "at": r.at, "level": r.level, "step": r.step, "message": r.message} for r in rows]
