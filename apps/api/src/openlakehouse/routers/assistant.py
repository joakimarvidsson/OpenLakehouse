"""Workspace assistant endpoints (ADR-0030). Suggestions only: nothing here executes SQL."""

from __future__ import annotations

import re
import threading
from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from .. import assistant
from ..config import get_settings
from ..security import Analyst, Viewer, audit

router = APIRouter(prefix="/assistant", tags=["assistant"])

# Local models are slow and memory-hungry: at most this many model calls at once; more get 429.
_SLOTS = threading.BoundedSemaphore(2)
TABLE_REF = r"^[a-z][a-z0-9_]{0,62}\.[A-Za-z_][A-Za-z0-9_]{0,127}$"


class SqlIn(BaseModel):
    question: str = Field(min_length=3, max_length=2000)
    tables: list[str] = Field(default_factory=list, max_length=10, description="Pinned tables, namespace.table")
    engine: Literal["duckdb", "trino"] = "duckdb"


class ExplainIn(BaseModel):
    sql: str = Field(min_length=1, max_length=20_000)
    engine: Literal["duckdb", "trino"] = "duckdb"


@router.get("/status")
def status(p: Viewer) -> dict[str, Any]:
    s = get_settings()
    host = urlsplit(s.assistant_url).hostname if s.assistant_url else None
    return {
        "configured": assistant.configured(),
        "model": s.assistant_model if s.assistant_url else None,
        "endpoint_host": host,
        "executes_sql": False,
        "sends": "your question and the schemas (names and types) of tables you can read; never table rows",
    }


def _call(fn, *args) -> dict[str, Any]:
    if not assistant.configured():
        raise HTTPException(503, "The assistant is not configured in this deployment (set OLH_ASSISTANT_URL)")
    if not _SLOTS.acquire(blocking=False):
        raise HTTPException(429, "The assistant is busy; try again in a moment")
    try:
        return fn(*args)
    except assistant.AssistantUnavailable as e:
        raise HTTPException(502, str(e)) from None
    finally:
        _SLOTS.release()


@router.post("/sql")
async def suggest_sql(body: SqlIn, p: Analyst) -> dict[str, Any]:
    bad = [t for t in body.tables if not re.match(TABLE_REF, t)]
    if bad:
        raise HTTPException(422, f"tables must be namespace.table: {', '.join(bad[:3])}")
    out = await run_in_threadpool(_call, assistant.generate_sql, body.question, body.tables, body.engine)
    audit(
        "assistant.sql",
        "allowed",
        p.username,
        body.question[:300],
        f"valid={out['valid']} attempts={out['attempts']} model={out['model']}",
    )
    return out


@router.post("/explain")
async def explain(body: ExplainIn, p: Analyst) -> dict[str, Any]:
    out = await run_in_threadpool(_call, assistant.explain_sql, body.sql, body.engine)
    audit("assistant.explain", "allowed", p.username, body.sql[:300])
    return out
