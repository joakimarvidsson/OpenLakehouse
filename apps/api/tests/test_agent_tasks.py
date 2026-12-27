"""Questions the agent answers on a schedule (ADR-0069): as their owner, read-only, into one private conversation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from test_agent import call, env  # noqa: F401 — the agent test fixture

DAILY = {"question": "Are any checks failing?", "cron": "0 7 * * *", "timezone": "Europe/Stockholm"}


@pytest.fixture
def queued(monkeypatch):
    """Runs what the scheduler queues at once, in the test's thread."""
    from openlakehouse import agent_tasks

    class Now:
        def submit(self, fn, *args):
            fn(*args)

    monkeypatch.setattr(agent_tasks, "_pool", Now())
    return agent_tasks


def _create(env, role="analyst", **kw):  # noqa: F811
    r = env["req"]("POST", "/assistant/tasks", role, json={**DAILY, **kw})
    assert r.status_code == 201, r.text
    return r.json()


def _list(env, role="analyst"):  # noqa: F811
    return env["req"]("GET", "/assistant/tasks", role).json()


LATER = timedelta(days=2)


def test_a_due_question_is_answered_as_its_owner_into_one_conversation(env, queued):  # noqa: F811
    from openlakehouse.db import utcnow

    t = _create(env)
    assert t["enabled"] and t["last_run_at"] is None and t["conversation_id"] is None
    assert queued.fire_due_tasks() == []  # not due yet
    for n in (1, 2):
        env["local"].script = [
            call("run_sql", {"sql": "DROP TABLE lakehouse.gld_sales.fct_orders"}),
            call("run_sql", {"sql": "SELECT 42 AS n"}),
            {"content": f"Answer {n}: 42."},
        ]
        assert queued.fire_due_tasks(utcnow() + n * LATER) == [t["id"]]
    assert env["sql"] == [("SELECT 42 AS n", "read", "analyst")] * 2  # the DROP never reached the engine
    # Each run starts from the question alone, not from the earlier answers.
    assert [m["role"] for m in env["local"].requests[-3]["messages"]] == ["system", "user"]
    (now,) = _list(env)
    assert now["last_run_at"] and now["last_error"] is None
    chat = env["req"]("GET", f"/assistant/conversations/{now['conversation_id']}", "analyst").json()
    assert chat["title"] == DAILY["question"]
    assert [m["content"] for m in chat["messages"]] == [
        DAILY["question"],
        "Answer 1: 42.",
        DAILY["question"],
        "Answer 2: 42.",
    ]
    assert env["req"]("GET", f"/assistant/conversations/{now['conversation_id']}", "viewer").status_code == 404
    # The list carries the newest answer to the question, not to what the owner asked in the same conversation later.
    assert now["last_answer"] == "Answer 2: 42."
    env["local"].script = [{"content": "Because."}]
    body = {"messages": [{"role": "user", "content": "Why?"}], "conversation_id": now["conversation_id"]}
    assert env["req"]("POST", "/assistant/agent", "analyst", json=body).status_code == 200
    assert _list(env)[0]["last_answer"] == "Answer 2: 42."


def test_a_deleted_conversation_is_replaced_and_a_failure_is_shown(env, queued):  # noqa: F811
    from openlakehouse.db import utcnow

    t = _create(env)
    env["local"].script = [{"content": "one"}]
    queued.fire_due_tasks(utcnow() + LATER)
    first = _list(env)[0]["conversation_id"]
    assert env["req"]("DELETE", f"/assistant/conversations/{first}", "analyst").status_code == 204
    env["local"].script = [{"content": "two"}]
    queued.fire_due_tasks(utcnow() + 2 * LATER)
    second = _list(env)[0]["conversation_id"]
    assert second and second != first
    env["local"].server.shutdown()
    env["local"].server.server_close()
    queued.fire_due_tasks(utcnow() + 3 * LATER)
    now = _list(env)[0]
    assert now["last_error"] and now["conversation_id"] == second and now["id"] == t["id"]


def test_the_owner_must_still_have_an_account_and_keeps_only_their_current_role(env, queued):  # noqa: F811
    from openlakehouse.db import User, session_scope, utcnow

    _create(env, "engineer")

    def change(**kw):
        with session_scope() as db:
            u = db.query(User).filter_by(username="engineer").one()
            for k, v in kw.items():
                setattr(u, k, v)
            db.commit()

    change(role="viewer")
    env["local"].script = [{"content": "ok"}]
    queued.fire_due_tasks(utcnow() + LATER)
    names = {t["function"]["name"] for t in env["local"].requests[-1]["tools"]}
    assert "propose_pipeline_run" not in names and "list_tables" in names
    asked = len(env["local"].requests)
    change(disabled=True)
    queued.fire_due_tasks(utcnow() + 2 * LATER)
    change(disabled=False)
    assert len(env["local"].requests) == asked and "disabled" in _list(env, "engineer")[0]["last_error"]


def test_paused_questions_are_not_asked_and_do_not_catch_up(env, queued):  # noqa: F811
    from openlakehouse.db import AgentTask, session_scope, utcnow

    path = f"/assistant/tasks/{_create(env)['id']}"
    assert env["req"]("PATCH", path, "analyst", json={"enabled": False}).json()["next_run_at"] is None
    assert queued.fire_due_tasks(utcnow() + LATER) == []
    with session_scope() as db:
        db.query(AgentTask).one().next_run_at = utcnow() - LATER
        db.commit()
    told = env["req"]("PATCH", path, "analyst", json={"tell": True}).json()  # and it stays paused
    assert told["tell"] and not told["enabled"]
    again = env["req"]("PATCH", path, "analyst", json={"enabled": True}).json()
    assert again["next_run_at"] and again["tell"]
    assert queued.fire_due_tasks() == []


def test_a_question_that_is_still_being_answered_is_not_asked_again(env, monkeypatch):  # noqa: F811
    from openlakehouse import agent_tasks
    from openlakehouse.db import utcnow

    class Never:
        def submit(self, *args):
            pass

    monkeypatch.setattr(agent_tasks, "_pool", Never())
    monkeypatch.setattr(agent_tasks, "_inflight", set())
    t = _create(env)
    assert agent_tasks.fire_due_tasks(utcnow() + LATER) == [t["id"]]
    assert agent_tasks.fire_due_tasks(utcnow() + 2 * LATER) == []


@pytest.mark.parametrize(
    ("change", "msg"),
    [
        ({"cron": "*/30 * * * *"}, "once an hour"),
        ({"cron": "0,30 8 * * *"}, "once an hour"),
        ({"cron": "0 7 * *  "}, "5 fields"),
        ({"cron": "0 7 30 2 *"}, "never fires"),
        ({"timezone": "Mars/Base"}, "time zone"),
        ({"question": "?"}, "at least 3"),
    ],
)
def test_a_schedule_must_be_valid_and_not_too_frequent(env, change, msg):  # noqa: F811
    r = env["req"]("POST", "/assistant/tasks", "analyst", json={**DAILY, **change})
    assert r.status_code == 422 and msg in r.text, r.text


def test_hourly_is_allowed_and_times_follow_the_time_zone():
    from openlakehouse.agent_tasks import check_cron

    noon = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
    assert check_cron("0 * * * *", "UTC", noon) == noon + timedelta(hours=1)
    assert check_cron("0 7 * * *", "Europe/Stockholm", noon) == datetime(2026, 12, 23, 6, 0, tzinfo=UTC)


def test_questions_are_private_limited_and_need_a_signed_in_person(env):  # noqa: F811
    from openlakehouse.agent_tasks import MAX_TASKS
    from openlakehouse.db import User, session_scope
    from openlakehouse.security import Principal, issue_notebook_token

    ids = [_create(env)["id"] for _ in range(MAX_TASKS)]
    assert env["req"]("POST", "/assistant/tasks", "analyst", json=DAILY).status_code == 409
    assert _list(env, "engineer") == []
    for method, kw in (("PATCH", {"json": {"enabled": False}}), ("DELETE", {})):
        assert env["req"](method, f"/assistant/tasks/{ids[0]}", "engineer", **kw).status_code == 404
    assert env["req"]("DELETE", f"/assistant/tasks/{ids[0]}", "analyst").status_code == 204
    assert len(_list(env)) == MAX_TASKS - 1
    with session_scope() as db:
        u = db.query(User).filter_by(username="analyst").one()
        token = issue_notebook_token(Principal(id=u.id, username=u.username, role=u.role), 600, "test")
    r = env["client"].post("/api/assistant/tasks", json=DAILY, headers={"Authorization": f"Bearer {token}"})
    assert r.status_code in (401, 403)


def test_the_scheduler_tick_asks_due_questions(env, queued, monkeypatch):  # noqa: F811
    from openlakehouse import agent_tasks
    from openlakehouse.pipelines.scheduler import Scheduler

    seen = []
    monkeypatch.setattr(agent_tasks, "fire_due_tasks", lambda: seen.append(1))
    Scheduler._ask_questions()
    assert seen == [1]


def test_the_agent_proposes_a_schedule_and_only_the_user_creates_it(env):  # noqa: F811
    def propose(**kw):
        args = {"question": "Which checks fail?", "cron": "0 7 * * 1-5", **kw}
        env["local"].script = [call("propose_question_schedule", args), {"content": "done"}]
        out = env["turn"]("viewer", "Tell me every weekday at 7 which checks fail").json()
        return out["proposals"], next(
            m["content"] for m in env["local"].requests[-1]["messages"] if m["role"] == "tool"
        )

    (p,), text = propose()
    assert p == {
        "kind": "question_schedule",
        "question": "Which checks fail?",
        "cron": "0 7 * * 1-5",
        "timezone": None,
    }
    assert text.startswith("Proposed.") and _list(env, "viewer") == []
    assert propose(timezone="Europe/Oslo")[0][0]["timezone"] == "Europe/Oslo"
    for kw, msg in (
        ({"cron": "*/5 * * * *"}, "once an hour"),
        ({"cron": ""}, "5 fields"),
        ({"question": ""}, "question is required"),
        ({"timezone": "Mars/Base"}, "time zone"),
    ):
        proposals, text = propose(**kw)
        assert proposals == [] and text.startswith("Error") and msg in text, text
