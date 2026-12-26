"""Questions the workspace agent answers on a schedule (ADR-0069).

The scheduler tick queues what is due on one worker thread, so scheduled questions never take both model slots from
people who are asking something now. Each run starts from the question alone, as its owner with their role at that
moment, and is added to one conversation of the owner. It has the agent's usual limits: it reads, and any change it
suggests waits there as a proposal.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select

from .db import AgentConversation, AgentTask, User, session_scope, utcnow
from .security import Principal, audit

log = logging.getLogger(__name__)

MAX_TASKS = 10  # per person
MIN_INTERVAL = timedelta(hours=1)  # a local model can take minutes per answer

_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="olh-ask")
_inflight: set[str] = set()
_lock = threading.Lock()


def submit(key: str, fn: Callable[..., None], *args: Any) -> bool:
    """Queue background work for the assistant unless the same work is waiting or running."""
    with _lock:
        if key in _inflight:
            return False
        _inflight.add(key)
    _pool.submit(fn, *args)
    return True


def finished(key: str) -> None:
    with _lock:
        _inflight.discard(key)


def check_cron(
    cron: str, timezone: str, now: datetime | None = None, what: str = "a question can be asked"
) -> datetime:
    """The first run of a schedule. Raises ValueError when it is not valid or runs more than once an hour."""
    from .pipelines.cron import Cron, validate_timezone

    validate_timezone(timezone)
    parsed = Cron.parse(cron)
    first = at = parsed.next_after(now or utcnow(), timezone)
    for _ in range(25):  # enough to see every gap of a day that is repeated
        following = parsed.next_after(at, timezone)
        if following - at < MIN_INTERVAL:
            raise ValueError(f"{what} at most once an hour")
        at = following
    return first


def _owner(user_id: str) -> Principal | None:
    with session_scope() as db:
        u = db.get(User, user_id)
        if u is None or u.disabled:
            return None
        return Principal(id=u.id, username=u.username, role=u.role)


def run_task(task_id: str) -> None:
    from .routers.assistant import answer_in_background

    conversation, error = None, None
    try:
        with session_scope() as db:
            t = db.get(AgentTask, task_id)
            if t is None:
                return
            owner_id, question, conversation = t.owner_id, t.question, t.conversation_id
            c = db.get(AgentConversation, conversation) if conversation else None
            if c is None or c.owner_id != owner_id:  # deleted by the owner: start a new one
                conversation = None
        p = _owner(owner_id)
        if p is None:
            error = "skipped: the owner's account is disabled or gone"
        else:
            conversation = answer_in_background(p, question, conversation)
    except Exception as e:  # noqa: BLE001 - one failing question must not stop the others
        log.exception("scheduled question %s failed", task_id)
        error = str(e)[:1000] or type(e).__name__
    finally:
        finished(task_id)
    with session_scope() as db:
        t = db.get(AgentTask, task_id)
        if t is not None:  # it may have been deleted meanwhile
            t.last_run_at, t.last_error, t.conversation_id = utcnow(), error, conversation
            db.commit()
    if error:
        audit("assistant.task.run", "failed", "scheduler", task_id, error[:300])


def fire_due_tasks(now: datetime | None = None) -> list[str]:
    """Called by the scheduler tick: queue every due question and set its next time. A question that is still being
    answered is skipped, and one that was missed while the platform was down is asked once."""
    from .pipelines.cron import Cron

    now = now or utcnow()
    queued = []
    with session_scope() as db:
        for t in db.scalars(select(AgentTask).where(AgentTask.enabled, AgentTask.next_run_at <= now)):
            t.next_run_at = Cron.parse(t.cron).next_after(now, t.timezone)
            queued.append(t.id)
        db.commit()
    return [i for i in queued if submit(i, run_task, i)]
