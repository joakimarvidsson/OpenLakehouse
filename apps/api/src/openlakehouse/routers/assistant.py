"""Workspace assistant endpoints (ADR-0030). Suggestions only: nothing here executes SQL."""

from __future__ import annotations

import json
import logging
import queue
import re
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from itertools import takewhile
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import agent, agent_tasks, ai_columns, assistant, describe, llm, metric_defs, suggest_metrics, suggest_tests
from ..config import PROD, get_settings
from ..db import AgentConversation, AgentMemory, AgentTask, MetricDef, get_db, session_scope, utcnow
from ..security import Analyst, Engineer, Principal, Viewer, audit, require_session
from . import catalog as catalog_routes
from . import mcp
from . import metric_definitions as metric_routes

router = APIRouter(prefix="/assistant", tags=["assistant"])
log = logging.getLogger(__name__)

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


def _agent_sends(cloud: list[str]) -> str:
    """What the agent sends to the model: unlike the two helpers in the SQL editor, it reads rows (ADR-0255)."""
    text = "the conversation and what the assistant looks up for it, with rows of tables that you can read"
    if not cloud:
        return text
    names = ", ".join(cloud)
    if get_settings().assistant_cloud_rows:
        return f"{text}. Cloud fallbacks ({names}) receive the same when the local model is unavailable"
    return f"{text}. Cloud fallbacks ({names}) can step in only as long as no rows were read"


@router.get("/status")
def status(p: Viewer) -> dict[str, Any]:
    chain = llm.providers()
    first = chain[0] if chain else None
    cloud = [c.name for c in chain if not c.local]
    sends = "your question and the schemas (names and types) of tables you can read; never table rows"
    if p.has_role("engineer"):
        sends += " or the contents of files, only their names"
    if cloud:
        sends += f". Cloud fallbacks ({', '.join(cloud)}) receive the same when the local model is unavailable"
    return {
        "configured": bool(chain),
        "model": first.model if first else None,
        "endpoint_host": first.host if first else None,
        "providers": [c.public() for c in chain],
        "executes_sql": False,
        "sends": sends,
        "agent_sends": _agent_sends(cloud),
    }


def _call(fn, *args) -> dict[str, Any]:
    if not assistant.configured():
        raise HTTPException(503, assistant.NOT_CONFIGURED)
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


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=20_000)


class AgentIn(BaseModel):
    messages: list[ChatMessage] = Field(min_length=1, max_length=40)
    conversation_id: str | None = Field(None, max_length=32, description="Saved conversation to continue")
    save: bool = Field(True, description="Save the turn to a conversation (ADR-0047)")


MAX_SAVED = 200  # messages kept per saved conversation; the oldest are dropped


def _agent(p, history: list[dict[str, Any]], on_step=None) -> dict[str, Any]:
    try:
        return agent.run(p, history, on_step).out()
    except llm.ModelUnavailable as e:
        raise assistant.AssistantUnavailable(str(e)) from None


def _owned(db: Session, p, conversation_id: str) -> AgentConversation:
    c = db.get(AgentConversation, conversation_id)
    if c is None or c.owner_id != p.id:  # someone else's conversation looks the same as a missing one
        raise HTTPException(404, "Conversation not found")
    return c


def _check(body: AgentIn, p, db: Session) -> list[dict[str, Any]]:
    if body.messages[-1].role != "user":
        raise HTTPException(422, "the last message must be the user's")
    saved = _owned(db, p, body.conversation_id).messages if body.conversation_id else []
    # Earlier answers that we know were given before any rows were read. All others stay with the local model
    # (ADR-0255), also those without a tool call, because they can repeat what an answer before them said.
    answers = [m for m in saved if m["role"] == "assistant"]
    without = {m["content"] for m in takewhile(lambda m: not agent.read_rows(m.get("steps")), answers)}
    return [{**m.model_dump(), "rows": m.role == "assistant" and m.content not in without} for m in body.messages]


def _finish(body: AgentIn, p, out: dict[str, Any]) -> dict[str, Any]:
    """Audit the turn and, unless ``save`` is off, append it to the caller's conversation."""
    question = body.messages[-1].content
    audit(
        "assistant.agent",
        "allowed",
        p.username,
        question[:300],
        f"steps={len(out['steps'])} proposals={len(out['proposals'])} model={out['model']} via={out['provider']}",
    )
    if not body.save:
        return {**out, "conversation_id": None}
    with session_scope() as db:  # its own session: a streamed turn finishes after the request's session closed
        return {**out, "conversation_id": _save(db, body, p, question, out)}


def _save(db: Session, body: AgentIn, p, question: str, out: dict[str, Any]) -> str:
    now = utcnow()
    if body.conversation_id:
        c = _owned(db, p, body.conversation_id)
    else:
        c = AgentConversation(owner_id=p.id, title=" ".join(question.split())[:200], messages=[], created_at=now)
        db.add(c)
    reply = {k: out[k] for k in ("steps", "proposals", "model", "provider", "unverified", "checked")}
    c.messages = [
        *c.messages,
        {"role": "user", "content": question},
        {"role": "assistant", "content": out["answer"], **reply},
    ][-MAX_SAVED:]
    c.updated_at = now
    db.commit()
    return c.id


@contextmanager
def background_slot() -> Iterator[None]:
    """A model slot for work that can wait, instead of answering 429."""
    if not _SLOTS.acquire(timeout=1800):
        raise assistant.AssistantUnavailable("The assistant was busy for 30 minutes")
    try:
        yield
    finally:
        _SLOTS.release()


def answer_in_background(p: Principal, question: str, conversation_id: str | None) -> str:
    """One saved turn for a scheduled question (ADR-0069)."""
    if not assistant.configured():
        raise assistant.AssistantUnavailable(assistant.NOT_CONFIGURED)
    body = AgentIn(messages=[ChatMessage(role="user", content=question)], conversation_id=conversation_id)
    with background_slot():
        out = _agent(p, [{"role": "user", "content": question}])
    return _finish(body, p, out)["conversation_id"]


@router.post("/agent")
async def agent_turn(body: AgentIn, p: Viewer, db: Annotated[Session, Depends(get_db)]) -> dict[str, Any]:
    """One turn of the workspace agent (ADR-0045): tools run as the caller, read-only; changes come back as
    proposals the user carries out themselves. The turn is saved to the caller's conversation (ADR-0047)."""
    history = _check(body, p, db)
    out = await run_in_threadpool(_call, _agent, p, history)
    return _finish(body, p, out)


@router.post("/agent/warm", status_code=202)
def warm_agent(p: Viewer) -> dict[str, bool]:
    """Called when the Assistant page opens: a local model starts reading the instructions and tools, so the first
    answer comes sooner (ADR-0063). Does nothing without a local model, or when it was done minutes ago."""
    from .. import agent

    return {"started": agent.warm(p)}


def _sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


@router.post("/agent/stream")
async def agent_stream(body: AgentIn, p: Viewer, db: Annotated[Session, Depends(get_db)]) -> StreamingResponse:
    """The same turn as ``POST /agent``, as server-sent events: ``step`` for each tool call as it finishes, then
    ``turn`` (the full result) or ``error`` (``{"status", "detail"}``). Local models can take minutes; this shows
    what the agent is doing meanwhile (ADR-0047)."""
    history = _check(body, p, db)
    if not assistant.configured():
        raise HTTPException(503, assistant.NOT_CONFIGURED)
    if not _SLOTS.acquire(blocking=False):
        raise HTTPException(429, "The assistant is busy; try again in a moment")
    events: queue.Queue[tuple[str, Any]] = queue.Queue()

    def work() -> None:
        try:
            events.put(("result", _agent(p, history, lambda step: events.put(("step", step)))))
        except assistant.AssistantUnavailable as e:
            events.put(("error", {"status": 502, "detail": str(e)}))
        except Exception:  # noqa: BLE001 - reported to the client, logged by the caller's handler
            log.exception("agent turn failed")
            events.put(("error", {"status": 500, "detail": "The agent failed; see the API log"}))
        finally:
            _SLOTS.release()

    threading.Thread(target=work, daemon=True, name="agent-turn").start()

    async def stream():
        while True:
            kind, data = await run_in_threadpool(events.get)
            if kind == "step":
                yield _sse("step", data)
            elif kind == "error":
                yield _sse("error", data)
                return
            else:
                yield _sse("turn", await run_in_threadpool(_finish, body, p, data))
                return

    return StreamingResponse(
        stream(), media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"}
    )


@router.get("/conversations")
def list_conversations(p: Viewer, db: Annotated[Session, Depends(get_db)]) -> list[dict[str, Any]]:
    """The caller's saved agent conversations, most recent first (at most 100)."""
    rows = db.scalars(
        select(AgentConversation)
        .where(AgentConversation.owner_id == p.id)
        .order_by(AgentConversation.updated_at.desc())
        .limit(100)
    ).all()
    return [{"id": c.id, "title": c.title, "updated_at": c.updated_at, "messages": len(c.messages or [])} for c in rows]


@router.get("/conversations/{conversation_id}")
def get_conversation(conversation_id: str, p: Viewer, db: Annotated[Session, Depends(get_db)]) -> dict[str, Any]:
    c = _owned(db, p, conversation_id)
    return {
        "id": c.id,
        "title": c.title,
        "created_at": c.created_at,
        "updated_at": c.updated_at,
        "messages": c.messages,
    }


@router.delete("/conversations/{conversation_id}", status_code=204)
def delete_conversation(conversation_id: str, p: Viewer, db: Annotated[Session, Depends(get_db)]) -> Response:
    db.delete(_owned(db, p, conversation_id))
    db.commit()
    audit("assistant.conversation.delete", "allowed", p.username, conversation_id)
    return Response(status_code=204)


# ---- notes the user saves for the agent (ADR-0057) -------------------------------------------------------------------


class MemoryIn(BaseModel):
    note: str = Field(min_length=3, max_length=agent.MEMORY_CHARS)


def _memory_out(m: AgentMemory) -> dict[str, Any]:
    return {"id": m.id, "note": m.note, "created_at": m.created_at}


@router.get("/memories")
def list_memories(p: Viewer, db: Annotated[Session, Depends(get_db)]) -> list[dict[str, Any]]:
    """What the agent remembers about the caller, oldest first."""
    rows = db.scalars(select(AgentMemory).where(AgentMemory.user_id == p.id).order_by(AgentMemory.created_at)).all()
    return [_memory_out(m) for m in rows]


@router.post("/memories", status_code=201)
def save_memory(
    body: MemoryIn,
    p: Annotated[Principal, Depends(require_session("viewer"))],
    db: Annotated[Session, Depends(get_db)],
) -> dict[str, Any]:
    """Save a note the user confirmed. Session tokens only: an app or a token cannot plant notes."""
    note = " ".join(body.note.split())
    rows = db.scalars(select(AgentMemory).where(AgentMemory.user_id == p.id)).all()
    if any(m.note == note for m in rows):
        raise HTTPException(409, "The assistant already remembers this")
    if len(rows) >= agent.MAX_MEMORIES:
        raise HTTPException(409, f"The assistant remembers at most {agent.MAX_MEMORIES} notes; forget one first")
    m = AgentMemory(user_id=p.id, note=note)
    db.add(m)
    db.commit()
    audit("assistant.memory.save", "allowed", p.username, m.id, note[:200])
    return _memory_out(m)


@router.delete("/memories/{memory_id}", status_code=204)
def forget_memory(
    memory_id: str,
    p: Annotated[Principal, Depends(require_session("viewer"))],
    db: Annotated[Session, Depends(get_db)],
) -> Response:
    m = db.get(AgentMemory, memory_id)
    if m is None or m.user_id != p.id:
        raise HTTPException(404, "Not found")
    db.delete(m)
    db.commit()
    audit("assistant.memory.forget", "allowed", p.username, memory_id)
    return Response(status_code=204)


# ---- questions asked on a schedule (ADR-0069) ------------------------------------------------------------------------

Person = Annotated[Principal, Depends(require_session("viewer"))]  # an app or a token cannot plant questions


ANSWER_CHARS = 600


class TaskIn(BaseModel):
    question: str = Field(min_length=3, max_length=2000)
    cron: str = Field(min_length=9, max_length=128, description="5 fields, at most once an hour")
    timezone: str = Field("UTC", max_length=64)


class TaskPatch(BaseModel):
    enabled: bool | None = None
    tell: bool | None = None  # also outside the platform, where an admin set that up (ADR-0202)


def _task_out(t: AgentTask) -> dict[str, Any]:
    keys = ("id", "question", "cron", "timezone", "enabled", "last_run_at", "last_error", "conversation_id", "tell")
    return {**{k: getattr(t, k) for k in keys}, "next_run_at": t.next_run_at if t.enabled else None}


def _last_answer(db: Session, t: AgentTask) -> str | None:
    """The start of the newest answer to the question, for the home page (ADR-0070)."""
    c = db.get(AgentConversation, t.conversation_id) if t.conversation_id else None
    if c is None or c.owner_id != t.owner_id:
        return None
    ms = c.messages or []
    for q, a in reversed(list(zip(ms, ms[1:], strict=False))):  # later messages can be the user's own follow-ups
        if q["role"] == "user" and q["content"] == t.question and a["role"] == "assistant":
            return a["content"][:ANSWER_CHARS]
    return None


def _task(db: Session, p: Principal, task_id: str) -> AgentTask:
    t = db.get(AgentTask, task_id)
    if t is None or t.owner_id != p.id:
        raise HTTPException(404, "Not found")
    return t


def _first_run(cron: str, timezone: str) -> datetime:
    try:
        return agent_tasks.check_cron(cron, timezone)
    except ValueError as e:
        raise HTTPException(422, str(e)) from None


@router.get("/tasks")
def list_tasks(p: Viewer, db: Annotated[Session, Depends(get_db)]) -> list[dict[str, Any]]:
    """The caller's scheduled questions with the start of the newest answer, oldest first."""
    rows = db.scalars(select(AgentTask).where(AgentTask.owner_id == p.id).order_by(AgentTask.created_at)).all()
    return [{**_task_out(t), "last_answer": _last_answer(db, t)} for t in rows]


@router.post("/tasks", status_code=201)
def create_task(body: TaskIn, p: Person, db: Annotated[Session, Depends(get_db)]) -> dict[str, Any]:
    """Have the agent answer a question on a schedule, as the caller. The answers go to one saved conversation."""
    first = _first_run(body.cron, body.timezone)
    if len(db.scalars(select(AgentTask.id).where(AgentTask.owner_id == p.id)).all()) >= agent_tasks.MAX_TASKS:
        raise HTTPException(409, f"You can schedule at most {agent_tasks.MAX_TASKS} questions; delete one first")
    cron = " ".join(body.cron.split())
    t = AgentTask(owner_id=p.id, question=body.question, cron=cron, timezone=body.timezone, next_run_at=first)
    db.add(t)
    db.commit()
    audit("assistant.task.create", "allowed", p.username, t.id, f"{t.cron} {t.timezone}: {t.question[:200]}")
    return _task_out(t)


@router.patch("/tasks/{task_id}")
def update_task(task_id: str, body: TaskPatch, p: Person, db: Annotated[Session, Depends(get_db)]) -> dict[str, Any]:
    """Pause a scheduled question or start it again, or let its answers be told outside the platform."""
    t = _task(db, p, task_id)
    if body.enabled and not t.enabled:
        t.next_run_at = _first_run(t.cron, t.timezone)  # not at once for the times it was paused
    t.enabled = t.enabled if body.enabled is None else body.enabled
    t.tell = t.tell if body.tell is None else body.tell
    db.commit()
    audit("assistant.task.update", "allowed", p.username, t.id, f"enabled={t.enabled} tell={t.tell}")
    return _task_out(t)


@router.delete("/tasks/{task_id}", status_code=204)
def delete_task(task_id: str, p: Person, db: Annotated[Session, Depends(get_db)]) -> Response:
    """Stop asking. The conversation with the answers so far stays."""
    db.delete(_task(db, p, task_id))
    db.commit()
    audit("assistant.task.delete", "allowed", p.username, task_id)
    return Response(status_code=204)


class DescribeIn(BaseModel):
    table: str = Field(pattern=r"^[a-z][a-z0-9_]{0,62}\.[a-z][a-z0-9_]{0,62}$", description="namespace.table")
    environment: str = Field("prod", max_length=16)


def _describe(ns: str, table: str, tbl: Any, upstream: list[str]) -> dict[str, Any]:
    try:
        return describe.suggest(ns, table, tbl, upstream)
    except llm.ModelUnavailable as e:
        raise assistant.AssistantUnavailable(str(e)) from None
    except describe.DescribeFailed as e:
        raise HTTPException(502, str(e)) from None


@router.post("/describe")
async def describe_table(body: DescribeIn, p: Viewer, db: Annotated[Session, Depends(get_db)]) -> dict[str, Any]:
    """Draft a table description and column descriptions from the table's metadata (ADR-0046). Sends names,
    types, existing descriptions and upstream table names, never rows; writes nothing."""
    env = catalog_routes.environment_param(body.environment)
    ns, table = body.table.split(".", 1)
    tbl = catalog_routes._load(ns, table, p, env)
    upstream = catalog_routes.upstream_of(db, env, ns, table)
    out = await run_in_threadpool(_call, _describe, ns, table, tbl, upstream)
    filled = sum(1 for c in out["columns"] if c["suggested"])
    audit(
        "assistant.describe",
        "allowed",
        p.username,
        f"{env}:{body.table}",
        f"columns={filled}/{len(out['columns'])} model={out['model']} via={out['provider']}",
    )
    return {**out, "environment": env}


class MetricsIn(BaseModel):
    table: str = Field(pattern=TABLE_REF, description="namespace.table")


@router.post("/metrics")
async def suggest_table_metrics(
    body: MetricsIn, p: Engineer, db: Annotated[Session, Depends(get_db)]
) -> dict[str, Any]:
    """Draft metrics for a table (ADR-0096) from its columns and their descriptions, never rows. Every suggestion is
    checked like a saved metric; nothing is saved."""
    ns, table = body.table.split(".", 1)
    tbl = catalog_routes._load(ns, table, p, PROD)
    columns = [{"name": f.name, "type": str(f.field_type), "doc": f.doc or ""} for f in tbl.schema().fields]
    existing = [metric_defs.definition(r) for r in db.scalars(select(MetricDef).order_by(MetricDef.name))]

    def check(m: metric_defs.MetricIn) -> metric_defs.MetricIn:
        try:
            return metric_routes.checked(m, p)
        except HTTPException as e:
            raise ValueError(str(e.detail)) from None

    def run() -> dict[str, Any]:
        try:
            return suggest_metrics.suggest(f"{ns}.{table}", tbl.properties.get("comment", ""), columns, existing, check)
        except llm.ModelUnavailable as e:
            raise assistant.AssistantUnavailable(str(e)) from None
        except suggest_tests.SuggestFailed as e:
            raise HTTPException(502, str(e)) from None

    out = await run_in_threadpool(_call, run)
    found = f"metrics={len(out['metrics'])} rejected={len(out['rejected'])} model={out['model']}"
    audit("assistant.metrics", "allowed", p.username, body.table, found)
    return out


class AiColumnsIn(BaseModel):
    params: dict[str, Any] = Field(description="Parameters of the pipeline ai_columns")
    environment: str = PROD


@router.post("/ai-columns/preview")
async def preview_ai_columns(body: AiColumnsIn, p: Engineer) -> dict[str, Any]:
    """Have the local model read the first rows for AI columns (ADR-0098), to see what a run would write. Saves
    nothing."""
    env = catalog_routes.environment_param(body.environment)

    def run() -> dict[str, Any]:
        try:
            params = ai_columns.pipeline.resolve_params(body.params)
            ns, table = ai_columns.parse(params).source.split(".", 1)
            tbl = catalog_routes._load(ns, table, p, env)
            return ai_columns.preview(
                params,
                tbl,
                lambda sql: mcp.query_service().execute(sql, "read", 10, principal=p, environment=env).rows,
            )
        except llm.ModelUnavailable as e:
            raise assistant.AssistantUnavailable(str(e)) from None
        except ValueError as e:
            raise HTTPException(422, str(e)) from None

    out = await run_in_threadpool(_call, run)
    audit(
        "assistant.ai_columns", "allowed", p.username, f"{env}:{body.params.get('source')}", f"rows={len(out['rows'])}"
    )
    return out


class ModelTestsIn(BaseModel):
    sql: str = Field(min_length=1, max_length=100_000)
    description: str = Field("", max_length=4000)
    tests: list[dict[str, Any]] = Field(default_factory=list, max_length=200, description="The model's current tests")


def _model_tests(body: ModelTestsIn) -> dict[str, Any]:
    try:
        return suggest_tests.suggest(body.sql, body.description, body.tests)
    except llm.ModelUnavailable as e:
        raise assistant.AssistantUnavailable(str(e)) from None
    except suggest_tests.SuggestFailed as e:
        raise HTTPException(502, str(e)) from None


@router.post("/model-tests")
async def suggest_model_tests(body: ModelTestsIn, p: Analyst) -> dict[str, Any]:
    """Draft data tests for a SQL model (ADR-0048) from its query and the schemas it reads, never rows. Every
    suggestion is validated like a saved test; nothing is saved."""
    out = await run_in_threadpool(_call, _model_tests, body)
    audit(
        "assistant.model_tests",
        "allowed",
        p.username,
        body.sql[:300],
        f"tests={len(out['tests'])} rejected={len(out['rejected'])} model={out['model']} via={out['provider']}",
    )
    return out
