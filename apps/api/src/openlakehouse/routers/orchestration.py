"""Schedules, backfills and run retries/cancellation (built-in scheduler; ADR-0015, ADR-0017)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import desc, func, select, update
from sqlalchemy.orm import Session, selectinload

from .. import integrations
from ..config import get_settings
from ..db import Backfill, PipelineRun, Schedule, get_db, utcnow
from ..pipelines.cron import Cron, CronError, validate_timezone
from ..pipelines.runner import runner
from ..pipelines.scheduler import ACTIVE, backfill_windows, scheduler
from ..schemas import RunOut, run_out
from ..security import Engineer, Viewer, audit

router = APIRouter(tags=["orchestration"])

TABLE_IDENT = r"^[a-z][a-z0-9_]{0,62}\.[A-Za-z_][A-Za-z0-9_]{0,127}$"
WatchTables = list[Annotated[str, Field(pattern=TABLE_IDENT)]]


# ---------------------------------------------------------------- schedules


class ScheduleIn(BaseModel):
    name: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9 _.\-]*$")
    pipeline: str
    # Exactly one of: a cron expression, the tables whose new snapshots trigger a run (ADR-0027), or a landing
    # path (landing/<folder>/<glob>) whose new files each trigger a run with ``source`` set to the file (ADR-0031).
    cron: str | None = Field(None, min_length=1, max_length=128)
    watch_tables: WatchTables | None = Field(None, min_length=1, max_length=20)
    watch_path: str | None = Field(None, min_length=1, max_length=256)
    timezone: str = "UTC"
    params: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True
    max_retries: int = Field(0, ge=0, le=10)
    retry_delay_s: int = Field(60, ge=0, le=3600)
    environment: str = Field("prod", min_length=1, max_length=16)


class SchedulePatch(BaseModel):
    cron: str | None = Field(None, min_length=1, max_length=128)
    watch_tables: WatchTables | None = Field(None, min_length=1, max_length=20)
    watch_path: str | None = Field(None, min_length=1, max_length=256)
    timezone: str | None = None
    params: dict[str, Any] | None = None
    enabled: bool | None = None
    max_retries: int | None = Field(None, ge=0, le=10)
    retry_delay_s: int | None = Field(None, ge=0, le=3600)


class ScheduleOut(BaseModel):
    id: str
    name: str
    pipeline: str
    trigger_type: str
    cron: str
    watch_tables: list[str]
    watch_path: str | None = None
    pending_files: int = 0
    last_checked_at: datetime | None
    timezone: str
    params: dict[str, Any]
    enabled: bool
    max_retries: int
    retry_delay_s: int
    next_run_at: datetime | None
    last_run_id: str | None
    last_run_status: str | None
    last_fired_at: datetime | None
    skipped_count: int
    created_by: str
    created_at: datetime
    environment: str = "prod"


def _schedule_out(sc: Schedule, db: Session) -> ScheduleOut:
    status = db.scalar(select(PipelineRun.status).where(PipelineRun.id == sc.last_run_id)) if sc.last_run_id else None
    return ScheduleOut(
        id=sc.id,
        name=sc.name,
        pipeline=sc.pipeline,
        trigger_type=sc.trigger_type or "cron",
        cron=sc.cron,
        watch_tables=sc.watch_tables or [],
        watch_path=sc.watch_path,
        pending_files=len((sc.watch_state or {}).get("pending", [])) if sc.trigger_type == "file" else 0,
        last_checked_at=sc.last_checked_at,
        timezone=sc.timezone,
        params=sc.params,
        enabled=sc.enabled,
        max_retries=sc.max_retries,
        retry_delay_s=sc.retry_delay_s,
        next_run_at=sc.next_run_at if sc.enabled else None,
        last_run_id=sc.last_run_id,
        last_run_status=status,
        last_fired_at=sc.last_fired_at,
        skipped_count=sc.skipped_count,
        created_by=sc.created_by,
        created_at=sc.created_at,
        environment=sc.environment or "prod",
    )


def _check_environment(env: str) -> str:
    try:
        get_settings().catalog_for(env)
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    return env


def _check_cron(expr: str, tz: str) -> datetime:
    try:
        validate_timezone(tz)
        return Cron.parse(expr).next_after(utcnow(), tz)
    except (CronError, ValueError) as e:
        raise HTTPException(422, str(e)) from None


def _resolve(pipeline: str, params: dict[str, Any]) -> dict[str, Any]:
    p = runner().pipelines.get(pipeline)
    if p is None:
        raise HTTPException(404, f"Unknown pipeline {pipeline}")
    try:
        return p.resolve_params(params)
    except (ValueError, TypeError) as e:
        raise HTTPException(422, str(e)) from None


def _check_watch_path(pipeline: str, path: str | None, params: dict[str, Any]) -> str:
    """Validate a file trigger's landing path and that the pipeline takes the file as its ``source`` parameter."""
    from ..landing import PREFIX, LandingPathError, landing_key

    p = runner().pipelines.get(pipeline)
    if p is None:
        raise HTTPException(404, f"Unknown pipeline {pipeline}")
    if "source" not in {x.name for x in p.params}:
        raise HTTPException(422, f"Pipeline {pipeline} has no 'source' parameter, so it cannot be triggered by files")
    if "source" in params:
        raise HTTPException(422, "Leave 'source' out of params: each run gets the file that arrived")
    raw = (path or "").strip().lstrip("/")
    rel = raw[len(PREFIX) + 1 :] if raw.startswith(f"{PREFIX}/") else raw
    if "/" not in rel:
        raise HTTPException(422, "watch_path must be landing/<folder>/<glob>, e.g. landing/orders/*.csv")
    if "*" in rel.rsplit("/", 1)[0] or "?" in rel or "[" in rel:
        raise HTTPException(422, "Only '*' in the file name is supported, e.g. landing/orders/*.csv")
    try:
        landing_key(rel, allow_glob=True)
    except LandingPathError as e:
        raise HTTPException(422, str(e)) from None
    normalized = f"{PREFIX}/{rel}"
    _resolve(pipeline, {**params, "source": normalized})
    return normalized


def _get_schedule(db: Session, schedule_id: str) -> Schedule:
    sc = db.get(Schedule, schedule_id)
    if sc is None:
        raise HTTPException(404, "Schedule not found")
    return sc


@router.get("/schedules", response_model=list[ScheduleOut])
def list_schedules(p: Viewer, db: Annotated[Session, Depends(get_db)]) -> list[ScheduleOut]:
    return [_schedule_out(sc, db) for sc in db.scalars(select(Schedule).order_by(Schedule.name))]


@router.post("/schedules", response_model=ScheduleOut, status_code=201)
def create_schedule(body: ScheduleIn, p: Engineer, db: Annotated[Session, Depends(get_db)]) -> ScheduleOut:
    given = [k for k in ("cron", "watch_tables", "watch_path") if getattr(body, k) is not None]
    if len(given) != 1:
        raise HTTPException(
            422,
            "Give exactly one of: a cron expression, watch_tables (tables whose changes trigger a run) or "
            "watch_path (landing/<folder>/<glob> whose new files trigger a run)",
        )
    kind = {"cron": "cron", "watch_tables": "table", "watch_path": "file"}[given[0]]
    nxt = _check_cron(body.cron or "", body.timezone) if kind == "cron" else None
    if kind != "cron":
        try:
            validate_timezone(body.timezone)
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
    watch_path = _check_watch_path(body.pipeline, body.watch_path, body.params) if kind == "file" else None
    if kind != "file":
        _resolve(body.pipeline, body.params)
    _check_environment(body.environment)
    if db.scalar(select(Schedule.id).where(Schedule.name == body.name)):
        raise HTTPException(409, f"Schedule {body.name!r} already exists")
    sc = Schedule(
        environment=body.environment,
        name=body.name,
        pipeline=body.pipeline,
        trigger_type=kind,
        cron=" ".join((body.cron or "").split()) if kind == "cron" else "",
        watch_tables=sorted(set(body.watch_tables)) if body.watch_tables else None,
        watch_path=watch_path,
        timezone=body.timezone,
        params=body.params,
        enabled=body.enabled,
        max_retries=body.max_retries,
        retry_delay_s=body.retry_delay_s,
        next_run_at=nxt,
        created_by=p.username,
    )
    db.add(sc)
    db.commit()
    what = {
        "cron": f"cron={sc.cron} tz={sc.timezone}",
        "table": f"watch={sc.watch_tables}",
        "file": f"path={watch_path}",
    }[kind]
    audit("schedule.create", "allowed", p.username, body.name, f"{body.pipeline} {what}")
    return _schedule_out(sc, db)


@router.get("/schedules/{schedule_id}", response_model=ScheduleOut)
def get_schedule(schedule_id: str, p: Viewer, db: Annotated[Session, Depends(get_db)]) -> ScheduleOut:
    return _schedule_out(_get_schedule(db, schedule_id), db)


@router.patch("/schedules/{schedule_id}", response_model=ScheduleOut)
def update_schedule(
    schedule_id: str, body: SchedulePatch, p: Engineer, db: Annotated[Session, Depends(get_db)]
) -> ScheduleOut:
    sc = _get_schedule(db, schedule_id)
    changes = body.model_dump(exclude_unset=True)
    if "params" in changes and sc.trigger_type != "file":
        _resolve(sc.pipeline, changes["params"])
    if sc.trigger_type == "file":
        if changes.get("cron") or changes.get("watch_tables"):
            raise HTTPException(422, "This schedule is triggered by arriving files; change watch_path instead")
        if "params" in changes:
            _check_watch_path(sc.pipeline, changes.get("watch_path") or sc.watch_path, changes["params"] or {})
        if changes.get("watch_path"):
            sc.watch_path = _check_watch_path(sc.pipeline, changes["watch_path"], changes.get("params") or sc.params)
            sc.watch_state = None  # new folder: record a fresh baseline
        for k, v in changes.items():
            if v is not None and k != "watch_path":
                setattr(sc, k, v)
        if changes.get("timezone"):
            try:
                validate_timezone(changes["timezone"])
            except ValueError as e:
                raise HTTPException(422, str(e)) from None
        sc.updated_at = utcnow()
        db.commit()
        audit("schedule.update", "allowed", p.username, sc.name, str(changes))
        return _schedule_out(sc, db)
    if changes.get("watch_path"):
        raise HTTPException(422, "Create a new schedule to trigger on arriving files")
    if sc.trigger_type == "table":
        if changes.get("cron"):
            raise HTTPException(422, "This schedule is triggered by table changes; it has no cron expression")
        for k, v in changes.items():
            if v is not None and k != "watch_tables":
                setattr(sc, k, v)
        if changes.get("watch_tables"):
            sc.watch_tables = sorted(set(changes["watch_tables"]))
        if changes.get("timezone"):
            try:
                validate_timezone(changes["timezone"])
            except ValueError as e:
                raise HTTPException(422, str(e)) from None
        sc.updated_at = utcnow()
        db.commit()
        audit("schedule.update", "allowed", p.username, sc.name, str(changes))
        return _schedule_out(sc, db)
    if changes.get("watch_tables"):
        raise HTTPException(422, "This schedule runs on a cron; create a new schedule to trigger on table changes")
    cron = " ".join((changes.get("cron") or sc.cron).split())
    tz = changes.get("timezone") or sc.timezone
    nxt = _check_cron(cron, tz)
    for k, v in changes.items():
        if v is not None:
            setattr(sc, k, v)
    sc.cron, sc.timezone = cron, tz
    if {"cron", "timezone", "enabled"} & changes.keys():
        sc.next_run_at = nxt
    sc.updated_at = utcnow()
    db.commit()
    audit("schedule.update", "allowed", p.username, sc.name, str(changes))
    return _schedule_out(sc, db)


@router.delete("/schedules/{schedule_id}", status_code=204)
def delete_schedule(schedule_id: str, p: Engineer, db: Annotated[Session, Depends(get_db)]) -> None:
    sc = _get_schedule(db, schedule_id)
    name = sc.name
    db.delete(sc)
    db.commit()
    audit("schedule.delete", "allowed", p.username, name, None)


@router.post("/schedules/{schedule_id}/trigger", response_model=RunOut, status_code=202)
def trigger_schedule(schedule_id: str, p: Engineer, db: Annotated[Session, Depends(get_db)]) -> RunOut:
    """Run the schedule's pipeline now with its parameters and retry policy."""
    sc = _get_schedule(db, schedule_id)
    if sc.trigger_type == "file":
        raise HTTPException(422, "A file-triggered schedule runs once per arriving file; run the pipeline directly")
    if db.scalar(select(PipelineRun.id).where(PipelineRun.schedule_id == sc.id, PipelineRun.status.in_(ACTIVE))):
        raise HTTPException(409, "A run of this schedule is already queued or running")
    try:
        run_id = runner().submit(
            sc.pipeline,
            sc.params,
            p.username,
            trigger="schedule",
            max_retries=sc.max_retries,
            retry_delay_s=sc.retry_delay_s,
            schedule_id=sc.id,
            environment=sc.environment or "prod",
        )
    except KeyError:
        raise HTTPException(404, f"Unknown pipeline {sc.pipeline}") from None
    sc.last_run_id, sc.last_fired_at = run_id, utcnow()
    db.commit()
    audit("schedule.trigger", "allowed", p.username, sc.name, f"run {run_id}")
    return _run(db, run_id)


@router.get("/schedules/{schedule_id}/runs", response_model=list[RunOut])
def schedule_runs(
    schedule_id: str, p: Viewer, db: Annotated[Session, Depends(get_db)], limit: int = Query(50, ge=1, le=500)
) -> list[RunOut]:
    _get_schedule(db, schedule_id)
    q = (
        select(PipelineRun)
        .options(selectinload(PipelineRun.steps))
        .where(PipelineRun.schedule_id == schedule_id)
        .order_by(desc(PipelineRun.created_at))
        .limit(limit)
    )
    return [run_out(r) for r in db.scalars(q)]


# ---------------------------------------------------------------- backfills


class BackfillIn(BaseModel):
    pipeline: str
    start: date
    end: date
    unit: Literal["day", "week", "month"] = "month"
    size: int = Field(1, ge=1, le=366)
    start_param: str = "start_date"
    end_param: str = "end_date"
    params: dict[str, Any] = Field(default_factory=dict)
    max_retries: int = Field(0, ge=0, le=10)
    retry_delay_s: int = Field(60, ge=0, le=3600)
    environment: str = Field("prod", min_length=1, max_length=16)


class BackfillOut(BaseModel):
    id: str
    pipeline: str
    status: str
    start_param: str
    end_param: str
    windows: list[list[str]]
    params: dict[str, Any]
    max_retries: int
    completed: int
    total: int
    error: str | None
    created_by: str
    created_at: datetime
    finished_at: datetime | None
    environment: str = "prod"
    runs: list[RunOut] = Field(default_factory=list)


MAX_WINDOWS = 1000


def _backfill_out(bf: Backfill, db: Session, with_runs: bool = False) -> BackfillOut:
    runs: list[RunOut] = []
    if with_runs:
        q = (
            select(PipelineRun)
            .options(selectinload(PipelineRun.steps))
            .where(PipelineRun.backfill_id == bf.id)
            .order_by(PipelineRun.backfill_index, PipelineRun.attempt)
        )
        runs = [run_out(r) for r in db.scalars(q)]
    return BackfillOut(
        id=bf.id,
        pipeline=bf.pipeline,
        status=bf.status,
        start_param=bf.start_param,
        end_param=bf.end_param,
        windows=bf.windows,
        params=bf.params,
        max_retries=bf.max_retries,
        completed=bf.completed,
        environment=bf.environment or "prod",
        total=len(bf.windows),
        error=bf.error,
        created_by=bf.created_by,
        created_at=bf.created_at,
        finished_at=bf.finished_at,
        runs=runs,
    )


def _get_backfill(db: Session, backfill_id: str) -> Backfill:
    bf = db.get(Backfill, backfill_id)
    if bf is None:
        raise HTTPException(404, "Backfill not found")
    return bf


@router.post("/backfills", response_model=BackfillOut, status_code=202)
def create_backfill(body: BackfillIn, p: Engineer, db: Annotated[Session, Depends(get_db)]) -> BackfillOut:
    pl = runner().pipelines.get(body.pipeline)
    if pl is None:
        raise HTTPException(404, f"Unknown pipeline {body.pipeline}")
    types = {x.name: x.type for x in pl.params}
    for name in (body.start_param, body.end_param):
        if types.get(name) != "date":
            raise HTTPException(422, f"{body.pipeline} has no date parameter {name!r}")
    if {body.start_param, body.end_param} & body.params.keys():
        raise HTTPException(422, "Window parameters are set by the backfill; remove them from params")
    try:
        windows = backfill_windows(body.start, body.end, body.unit, body.size)
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    if len(windows) > MAX_WINDOWS:
        raise HTTPException(422, f"Backfill would create {len(windows)} runs (max {MAX_WINDOWS}); use a larger window")
    _resolve(body.pipeline, {**body.params, body.start_param: str(body.start), body.end_param: str(body.end)})
    _check_environment(body.environment)
    bf = Backfill(
        environment=body.environment,
        pipeline=body.pipeline,
        start_param=body.start_param,
        end_param=body.end_param,
        windows=[[str(a), str(b)] for a, b in windows],
        params=body.params,
        max_retries=body.max_retries,
        retry_delay_s=body.retry_delay_s,
        created_by=p.username,
    )
    db.add(bf)
    db.commit()
    audit("backfill.create", "allowed", p.username, body.pipeline, f"{body.start}..{body.end} {len(windows)} windows")
    scheduler().tick_soon()
    return _backfill_out(bf, db)


@router.get("/backfills", response_model=list[BackfillOut])
def list_backfills(
    p: Viewer, db: Annotated[Session, Depends(get_db)], limit: int = Query(50, ge=1, le=500)
) -> list[BackfillOut]:
    return [_backfill_out(b, db) for b in db.scalars(select(Backfill).order_by(desc(Backfill.created_at)).limit(limit))]


@router.get("/backfills/{backfill_id}", response_model=BackfillOut)
def get_backfill(backfill_id: str, p: Viewer, db: Annotated[Session, Depends(get_db)]) -> BackfillOut:
    return _backfill_out(_get_backfill(db, backfill_id), db, with_runs=True)


@router.post("/backfills/{backfill_id}/cancel", response_model=BackfillOut)
def cancel_backfill(backfill_id: str, p: Engineer, db: Annotated[Session, Depends(get_db)]) -> BackfillOut:
    """Stop launching new windows and cancel queued runs. A window already running finishes."""
    bf = _get_backfill(db, backfill_id)
    if bf.status != "running":
        raise HTTPException(409, f"Backfill is {bf.status}")
    bf.status, bf.finished_at = "cancelled", utcnow()
    db.commit()
    queued = db.scalars(
        select(PipelineRun.id).where(PipelineRun.backfill_id == bf.id, PipelineRun.status == "queued")
    ).all()
    for run_id in queued:
        runner().cancel(run_id)
    audit("backfill.cancel", "allowed", p.username, bf.pipeline, f"backfill {bf.id}")
    db.refresh(bf)
    return _backfill_out(bf, db, with_runs=True)


# ---------------------------------------------------------------- runs: retry / cancel


def _run(db: Session, run_id: str) -> RunOut:
    db.expire_all()
    run = db.scalar(select(PipelineRun).options(selectinload(PipelineRun.steps)).where(PipelineRun.id == run_id))
    if run is None:
        raise HTTPException(404, "Run not found")
    return run_out(run)


@router.post("/pipelines/runs/{run_id}/retry", response_model=RunOut, status_code=202)
def retry_run(run_id: str, p: Engineer, db: Annotated[Session, Depends(get_db)]) -> RunOut:
    """Re-run a finished, failed or cancelled run with the same parameters (a new manual run)."""
    old = db.get(PipelineRun, run_id)
    if old is None:
        raise HTTPException(404, "Run not found")
    if old.status in ACTIVE:
        raise HTTPException(409, f"Run is {old.status}")
    try:
        new_id = runner().submit(
            old.pipeline, old.params, p.username, trigger="manual", environment=old.environment or "prod"
        )
    except KeyError:
        raise HTTPException(404, f"Unknown pipeline {old.pipeline}") from None
    except (ValueError, TypeError) as e:
        raise HTTPException(422, str(e)) from None
    db.execute(update(PipelineRun).where(PipelineRun.id == new_id).values(retry_of=old.retry_of or old.id))
    db.commit()
    audit("pipeline.retry", "allowed", p.username, old.pipeline, f"run {new_id} retries {run_id}")
    return _run(db, new_id)


@router.post("/pipelines/runs/{run_id}/cancel", response_model=RunOut)
def cancel_run(run_id: str, p: Engineer, db: Annotated[Session, Depends(get_db)]) -> RunOut:
    """Cancel a queued run (for example a pending retry). Running runs cannot be interrupted yet."""
    old = db.get(PipelineRun, run_id)
    if old is None:
        raise HTTPException(404, "Run not found")
    if not runner().cancel(run_id):
        raise HTTPException(409, f"Only queued runs can be cancelled (run is {old.status})")
    audit("pipeline.cancel", "allowed", p.username, old.pipeline, f"run {run_id}")
    return _run(db, run_id)


@router.get("/orchestration/status")
def orchestration_status(p: Viewer, db: Annotated[Session, Depends(get_db)]) -> dict[str, Any]:
    sch = scheduler()
    counts = dict(db.execute(select(PipelineRun.status, func.count()).group_by(PipelineRun.status)).all())
    st = integrations.status()
    r = runner()
    return {
        "executor": r.executor,
        "dagster": st["dagster"],
        "lineage_export": st["lineage_export"],
        "last_reconcile_error": r.last_reconcile_error,
        "scheduler_alive": sch.alive,
        "last_tick": sch.last_tick,
        "last_error": sch.last_error,
        "active_runs": sorted(r.active()),
        "runs_by_status": counts,
        "schedules_enabled": db.scalar(select(func.count()).select_from(Schedule).where(Schedule.enabled.is_(True))),
        "backfills_running": db.scalar(select(func.count()).select_from(Backfill).where(Backfill.status == "running")),
    }
