"""Table-change triggers (ADR-0027): fire on new snapshots, baseline first, no self-loops, wait while busy."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from openlakehouse.pipelines.scheduler import Scheduler, changed_tables
from openlakehouse.security import Principal


def test_changed_tables_baseline_new_snapshots_and_own_writes():
    watch = ["a.x", "a.y"]
    cur = {"a.x": ("1", None), "a.y": ("", None)}
    changed, state = changed_tables(watch, {}, cur, set())
    assert changed == [] and state == {"a.x": "1", "a.y": ""}  # first check: baseline only
    cur = {"a.x": ("2", "r-ext"), "a.y": ("", None)}
    assert changed_tables(watch, state, cur, set())[0] == ["a.x"]
    assert changed_tables(watch, state, cur, {"r-ext"})[0] == []  # written by this schedule's own run
    cur = {"a.x": ("1", None), "a.y": ("5", None)}  # a missing table appears with data
    assert changed_tables(watch, state, cur, set())[0] == ["a.y"]
    cur = {"a.x": ("", None), "a.y": ("", None)}  # a table disappears: no fire
    assert changed_tables(watch, state, cur, set())[0] == []


class _Runner:
    executor = "inprocess"

    def __init__(self):
        self.pipelines = {"p": object()}
        self.submitted: list[dict[str, Any]] = []

    def submit(self, name, params, user, *, trigger, schedule_id, db, **kw):
        from openlakehouse.db import PipelineRun

        run = PipelineRun(
            pipeline=name, params=params, triggered_by=user, status="queued", trigger=trigger, schedule_id=schedule_id
        )
        db.add(run)
        db.flush()
        self.submitted.append({"id": run.id, "user": user, "trigger": trigger})
        return run.id


@pytest.fixture
def sensor(control_db):
    snaps: dict[str, tuple[str, str | None]] = {"lake.src": ("1", None)}
    with control_db.session_scope() as s:
        s.add(
            control_db.Schedule(
                id="s1",
                name="on-src",
                pipeline="p",
                cron="",
                trigger_type="table",
                watch_tables=["lake.src"],
                created_by="eng",
            )
        )
        s.commit()
    r = _Runner()
    sch = Scheduler(r, snapshots=lambda tables: {t: snaps.get(t, ("", None)) for t in tables})
    return control_db, sch, r, snaps


def _set_status(db, run_id, status):
    with db.session_scope() as s:
        s.get(db.PipelineRun, run_id).status = status
        s.commit()


def test_scheduler_fires_once_per_change_waits_while_busy_and_ignores_own_writes(sensor):
    db, sch, r, snaps = sensor
    sch._check_table_triggers(force=True)
    assert r.submitted == []  # baseline
    snaps["lake.src"] = ("2", None)
    sch._check_table_triggers(force=True)
    assert len(r.submitted) == 1 and r.submitted[0]["trigger"] == "table" and r.submitted[0]["user"] == "table:on-src"
    sch._check_table_triggers(force=True)
    assert len(r.submitted) == 1  # no new snapshot
    first = r.submitted[0]["id"]

    snaps["lake.src"] = ("3", None)  # changes while the run is still queued: kept pending
    sch._check_table_triggers(force=True)
    assert len(r.submitted) == 1
    _set_status(db, first, "succeeded")
    sch._check_table_triggers(force=True)
    assert len(r.submitted) == 2

    _set_status(db, r.submitted[1]["id"], "succeeded")
    snaps["lake.src"] = ("4", r.submitted[1]["id"])  # the schedule's own run wrote the watched table
    sch._check_table_triggers(force=True)
    assert len(r.submitted) == 2
    with db.session_scope() as s:
        sc = s.get(db.Schedule, "s1")
        assert sc.watch_state == {"lake.src": "4"} and sc.last_checked_at is not None


def test_disabled_trigger_and_catalog_outage(sensor):
    db, sch, r, snaps = sensor
    sch._check_table_triggers(force=True)
    with db.session_scope() as s:
        s.get(db.Schedule, "s1").enabled = False
        s.commit()
    snaps["lake.src"] = ("9", None)
    sch._check_table_triggers(force=True)
    assert r.submitted == []

    def boom(tables):
        raise RuntimeError("catalog down")

    with db.session_scope() as s:
        s.get(db.Schedule, "s1").enabled = True
        s.commit()
    sch.snapshots = boom
    sch._check_table_triggers(force=True)  # does not raise, keeps state
    with db.session_scope() as s:
        assert s.get(db.Schedule, "s1").watch_state == {"lake.src": "1"}


def test_interval_limits_checks(sensor, monkeypatch):
    db, sch, r, snaps = sensor
    calls = []
    sch.snapshots = lambda tables: calls.append(1) or {t: ("1", None) for t in tables}
    sch._check_table_triggers()
    sch._check_table_triggers()
    assert len(calls) == 1


# ------------------------------------------------------------------ API


@pytest.fixture
def client(control_db, monkeypatch):
    from openlakehouse.main import create_app
    from openlakehouse.pipelines import runner as runner_mod
    from openlakehouse.pipelines.base import Param, Pipeline
    from openlakehouse.routers import orchestration
    from openlakehouse.security import current_principal

    class _R:
        pipelines = {"p": Pipeline("p", "P", "", "test", [], params=[Param("x", "integer", 1)])}

    monkeypatch.setattr(orchestration, "runner", lambda: _R())
    monkeypatch.setattr(runner_mod, "runner", lambda: _R())
    app = create_app(run_startup=False)
    who = {"p": Principal("eng", "eng", "engineer")}
    app.dependency_overrides[current_principal] = lambda: who["p"]
    tc = TestClient(app)
    tc.who = who
    return tc


def test_api_table_trigger_schedules(client):
    r = client.post("/api/schedules", json={"name": "t1", "pipeline": "p", "watch_tables": ["gld_x.b", "gld_x.a"]})
    assert r.status_code == 201, r.text
    out = r.json()
    assert out["trigger_type"] == "table" and out["watch_tables"] == ["gld_x.a", "gld_x.b"] and out["cron"] == ""
    assert out["next_run_at"] is None
    sid = out["id"]
    assert client.post("/api/schedules", json={"name": "t2", "pipeline": "p"}).status_code == 422
    both = {"name": "t3", "pipeline": "p", "cron": "* * * * *", "watch_tables": ["a.b"]}
    assert client.post("/api/schedules", json=both).status_code == 422
    for bad in (["nodot"], ["a.b; drop"], ["../x.y"], []):
        assert (
            client.post("/api/schedules", json={"name": "t4", "pipeline": "p", "watch_tables": bad}).status_code == 422
        )
    r = client.patch(f"/api/schedules/{sid}", json={"watch_tables": ["gld_x.c"], "params": {"x": 2}})
    assert r.status_code == 200 and r.json()["watch_tables"] == ["gld_x.c"] and r.json()["params"] == {"x": 2}
    assert client.patch(f"/api/schedules/{sid}", json={"cron": "* * * * *"}).status_code == 422
    c = client.post("/api/schedules", json={"name": "c1", "pipeline": "p", "cron": "0 * * * *"}).json()
    assert c["trigger_type"] == "cron" and c["watch_tables"] == []
    assert client.patch(f"/api/schedules/{c['id']}", json={"watch_tables": ["a.b"]}).status_code == 422
    client.who["p"] = Principal("ana", "ana", "analyst")
    assert (
        client.post("/api/schedules", json={"name": "t5", "pipeline": "p", "watch_tables": ["a.b"]}).status_code == 403
    )


def test_the_columns_of_new_tables_are_read_after_a_run(sensor, monkeypatch):
    """Tables that runs write after the start are known before somebody asks about them."""
    from openlakehouse import assistant

    db, sch, _, _ = sensor
    asked, free = [], [None, True]
    monkeypatch.setattr(assistant, "learn_columns", lambda new_only=False: asked.append(new_only) or free.pop(0))
    sch._read_new_tables()
    assert not asked  # no run ended
    with db.session_scope() as s:
        run = db.PipelineRun(id="r1", pipeline="p", status="succeeded", triggered_by="eng", finished_at=db.utcnow())
        s.add(run)
        s.commit()
    sch._read_new_tables()
    sch._read_new_tables()  # it was still reading the first time
    assert asked == [True, True]
    sch._last_new_tables_check += timedelta(seconds=10)
    sch._read_new_tables()
    assert asked == [True, True]
