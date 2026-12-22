from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.orm import Session, selectinload

from ..db import PipelineRun, RunExplanation, RunLog, get_db
from ..pipelines.runner import runner
from ..schemas import ExplanationOut, RunOut, run_out
from ..security import Engineer, Viewer, audit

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
