"""The assistant looks into failed runs that nobody was watching (ADR-0071).

The scheduler tick picks one finished chain of attempts at a time and queues it on the worker thread of the scheduled
questions. The agent works with a viewer's tools and only on the local model, since everyone who can see the run can
read the result and nobody asked for the spending. The same error of the same pipeline is explained once a day.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta

from sqlalchemy import func, select

from . import agent, agent_tasks, llm
from .config import get_settings
from .db import PipelineRun, RunExplanation, session_scope, utcnow
from .security import Principal, audit

log = logging.getLogger(__name__)

RECENT = timedelta(hours=1)  # older failures are not looked into, for example after the platform was down
REPEAT = timedelta(days=1)
MAX_PER_DAY = 20
QUESTION = (
    "Run {run} of the pipeline {pipeline} failed. Look at the run and its log and explain in at most five sentences "
    "why it failed and what to check or fix first. Say so when the log does not show the cause. Nobody is here to "
    "answer questions."
)
READER = Principal(id="", username="assistant", role="viewer")


def _signature(error: str | None) -> str:
    """The error without the ids, times and counts that differ between runs."""
    return re.sub(r"\b[0-9a-f]{8,}\b|\d+", "#", error or "")


def _next(db, now: datetime) -> PipelineRun | None:
    """The newest failure without an explanation: not started by hand (that person sees it), no retry left."""
    return db.scalars(
        select(PipelineRun)
        .outerjoin(RunExplanation, RunExplanation.run_id == PipelineRun.id)
        .where(
            PipelineRun.status == "failed",
            PipelineRun.trigger != "manual",
            PipelineRun.attempt > PipelineRun.max_retries,
            PipelineRun.finished_at >= now - RECENT,
            RunExplanation.run_id.is_(None),
        )
        .order_by(PipelineRun.finished_at.desc())
        .limit(1)
    ).first()


def _same_failure(db, run: PipelineRun, now: datetime) -> RunExplanation | None:
    rows = db.execute(
        select(RunExplanation, PipelineRun.error)
        .join(PipelineRun, PipelineRun.id == RunExplanation.run_id)
        .where(
            PipelineRun.pipeline == run.pipeline,
            RunExplanation.text.is_not(None),
            RunExplanation.same_as.is_(None),
            RunExplanation.created_at >= now - REPEAT,
        )
    )
    return next((e for e, error in rows if _signature(error) == _signature(run.error)), None)


def explain(run_id: str, pipeline: str) -> None:
    from .routers.assistant import background_slot

    text = model = error = None
    question = QUESTION.format(run=run_id, pipeline=pipeline)
    try:
        with background_slot():
            turn = agent.run(READER, [{"role": "user", "content": question}], unattended=True)
        text, model = turn.answer, turn.model
    except llm.ModelUnavailable as e:
        error = str(e)[:1000]
    except Exception as e:  # noqa: BLE001 - recorded on the run; the worker thread goes on
        log.exception("explaining run %s failed", run_id)
        error = str(e)[:1000] or type(e).__name__
    try:
        with session_scope() as db:
            if db.get(PipelineRun, run_id) is not None:
                db.add(RunExplanation(run_id=run_id, text=text, model=model, error=error))
                db.commit()
    finally:
        agent_tasks.finished(f"run:{run_id}")
    audit("assistant.run.explain", "failed" if error else "allowed", "scheduler", run_id, error and error[:300])


def explain_due(now: datetime | None = None) -> str | None:
    """Called by the scheduler tick. Returns the id of the run it queued, if any."""
    if not (get_settings().assistant_explain_failures and any(p.local for p in llm.providers())):
        return None
    now = now or utcnow()
    with session_scope() as db:
        run = _next(db, now)
        if run is None:
            return None
        if same := _same_failure(db, run, now):
            db.add(RunExplanation(run_id=run.id, text=same.text, model=same.model, same_as=same.run_id))
            db.commit()
            return None
        today = select(func.count()).where(RunExplanation.created_at >= now - REPEAT, RunExplanation.same_as.is_(None))
        if (db.scalar(today) or 0) >= MAX_PER_DAY:
            return None
        run_id, pipeline = run.id, run.pipeline
    return run_id if agent_tasks.submit(f"run:{run_id}", explain, run_id, pipeline) else None
