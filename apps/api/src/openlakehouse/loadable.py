"""Data that nobody has loaded yet, but a pipeline could (ADR-0124), and the list of all such data (ADR-0128).

Somebody asks for the price of copper, and no table has it. "There is no such data" is true and of little use: the
pipeline that loads it is installed and has never run. A pipeline names the topics it brings data on. When a question
has one of them and no Gold table of the pipeline exists, the pipeline is worth a hint.
"""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from . import dashboards
from .config import PROD
from .db import PipelineRun, Schedule
from .lakehouse.catalog import get_catalog
from .pipelines.base import Pipeline
from .pipelines.runner import runner


def words(text: str) -> list[str]:
    """Lower-case words without the ending of a plural, so that "bond yields" and "the yield of a bond" can meet."""

    def singular(w: str) -> str:
        if len(w) > 4 and w.endswith("ies"):
            return w[:-3] + "y"
        return w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w

    return [singular(w) for w in re.findall(r"[a-z0-9]+", text.lower())]


def matches(question: str, topics: tuple[str, ...]) -> int:
    """How many of the topics the question names. A topic of several words has to be there as a whole."""
    asked = f" {' '.join(words(question))} "
    return sum(f" {' '.join(words(t))} " in asked for t in topics)


def _rank(question: str, pipeline: Pipeline) -> tuple[int, int, str]:
    """More topics first, then the longer ones, which say more, then by name: the order in which Python finds the
    plugins differs from one installation to the next."""
    hit = [t for t in pipeline.topics if matches(question, (t,))]
    return -len(hit), -sum(len(words(t)) for t in hit), pipeline.name


def gold_tables(pipeline: Pipeline) -> list[str]:
    return [t for s in pipeline.steps for t in s.outputs if t.startswith("gld_")]


def _exists(ident: str) -> bool:
    return get_catalog("read", PROD).table_exists(ident)


def fitting(question: str, limit: int = 2) -> list[dict[str, Any]]:
    """The pipelines that would bring what the question is about, best first. One whose tables are there is left out,
    also when the user may not read them: then the answer is not to load them again."""
    ranked = sorted(
        (p for p in runner().pipelines.values() if matches(question, p.topics)), key=lambda p: _rank(question, p)
    )
    out: list[dict[str, Any]] = []
    for p in ranked:
        if len(out) == limit:
            break
        tables = gold_tables(p)
        if tables and not any(_exists(t) for t in tables):
            out.append({"pipeline": p.name, "description": p.description, "would_build": tables})
    return out


def _title(p: Pipeline) -> str:
    return p.title.split(":")[0]


def _last_good(db: Session, pipeline: str) -> PipelineRun | None:
    good = (PipelineRun.pipeline == pipeline, PipelineRun.environment == PROD, PipelineRun.status == "succeeded")
    return db.scalar(select(PipelineRun).where(*good).order_by(desc(PipelineRun.finished_at)).limit(1))


def _plan(p: Pipeline, loaded: PipelineRun | None) -> dict[str, Any] | None:
    if p.refresh is None:
        return None
    return {
        "name": f"Keep {_title(p)} up to date",
        "cron": p.refresh.cron,
        "timezone": p.refresh.timezone,
        "params": p.refresh_params(loaded.params if loaded else None),
    }


def refresh_plan(db: Session, pipeline: str) -> dict[str, Any] | None:
    """The schedule that keeps the data of a pipeline up to date (ADR-0129), if it says when new data comes."""
    p = runner().pipelines.get(pipeline)
    return _plan(p, _last_good(db, pipeline)) if p else None


def sources(db: Session) -> list[dict[str, Any]]:
    """Every pipeline that brings real data, with what became of it: ``loaded``, ``loading``, ``failed`` or
    ``not_loaded``. ``blocked`` says why a run with the defaults would be refused, such as a setting that is missing.
    ``refresh`` is the schedule that would keep it up to date, ``schedule`` the one that it has (ADR-0129)."""
    boards = {t["pipeline"]: name for name, t in dashboards.TEMPLATES.items() if t.get("pipeline")}
    out = []
    for p in sorted((p for p in runner().pipelines.values() if p.topics), key=lambda p: p.title.lower()):
        runs = select(PipelineRun).where(PipelineRun.pipeline == p.name, PipelineRun.environment == PROD)
        last = db.scalar(runs.order_by(desc(PipelineRun.created_at)).limit(1))
        loaded = _last_good(db, p.name)
        there = any(_exists(t) for t in gold_tables(p))
        if last and last.status in ("queued", "running"):
            state = "loading"
        elif there:
            state = "loaded"
        else:
            state = "failed" if last and last.status == "failed" else "not_loaded"
        blocked = None
        try:
            p.resolve_params({})
        except ValueError as e:
            blocked = str(e)
        plans = select(Schedule).where(Schedule.pipeline == p.name, Schedule.environment == PROD)
        plan = db.scalar(plans.order_by(desc(Schedule.enabled), Schedule.next_run_at).limit(1))
        out.append(
            {
                "pipeline": p.name,
                "title": _title(p),
                "description": p.description,
                "state": state,
                "blocked": blocked,
                "terms": p.terms,
                "run_id": last.id if last else None,
                "loaded_at": loaded.finished_at if loaded and there else None,
                "dashboard_template": boards.get(p.name),
                "example": p.example,
                "refresh": _plan(p, loaded),
                "schedule": {
                    "id": plan.id,
                    "enabled": plan.enabled,
                    "next_run_at": plan.next_run_at if plan.enabled else None,
                }
                if plan
                else None,
            }
        )
    return out
