"""File-arrival triggers (ADR-0031): one run per new landing file, baseline first, sequential, no overlap."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from openlakehouse.pipelines.scheduler import MAX_TRACKED_FILES, Scheduler, new_files
from openlakehouse.security import Principal


class _Runner:
    executor = "inprocess"

    def __init__(self):
        self.pipelines = {"p": object()}
        self.submitted: list[dict] = []

    def submit(self, name, params, user, *, trigger, schedule_id, db, **kw):
        from openlakehouse.db import PipelineRun

        run = PipelineRun(
            pipeline=name, params=params, triggered_by=user, status="queued", trigger=trigger, schedule_id=schedule_id
        )
        db.add(run)
        db.flush()
        self.submitted.append({"id": run.id, "user": user, "trigger": trigger})
        return run.id


def _set_status(db, run_id, status):
    with db.session_scope() as s:
        s.get(db.PipelineRun, run_id).status = status
        s.commit()


def test_new_files_baseline_order_and_forgetting():
    files = [("landing/o/a.csv", 10.0), ("landing/o/b.csv", 20.0)]
    fresh, state = new_files(files, None)
    assert fresh == [] and state == {"seen": ["landing/o/a.csv", "landing/o/b.csv"], "pending": []}
    files += [("landing/o/d.csv", 31.0), ("landing/o/c.csv", 30.0), ("landing/o/c2.csv", 30.0)]
    fresh, state = new_files(files, state)
    assert fresh == ["landing/o/c.csv", "landing/o/c2.csv", "landing/o/d.csv"]  # oldest first, then by name
    assert state["pending"] == fresh
    assert new_files(files, state)[0] == []  # nothing new
    # A queued file deleted before it ran is dropped; a deleted file uploaded again later is new again.
    files = [f for f in files if f[0] not in ("landing/o/a.csv", "landing/o/c.csv")]
    _, state = new_files(files, state)
    assert state["pending"] == ["landing/o/c2.csv", "landing/o/d.csv"]
    assert "landing/o/a.csv" not in state["seen"]
    assert new_files([*files, ("landing/o/a.csv", 99.0)], state)[0] == ["landing/o/a.csv"]


def test_new_files_caps_the_queue():
    _, state = new_files([], None)
    many = [(f"landing/o/f{i:05d}.csv", float(i)) for i in range(MAX_TRACKED_FILES + 5)]
    fresh, state = new_files(many, state)
    assert len(fresh) == MAX_TRACKED_FILES and len(state["pending"]) == MAX_TRACKED_FILES
    assert new_files(many, state)[0] == []  # queue full: the rest wait


@pytest.fixture
def sensor(control_db):
    listing: list[tuple[str, float]] = [("landing/orders/old.csv", 1.0)]
    with control_db.session_scope() as s:
        s.add(
            control_db.Schedule(
                id="f1",
                name="on-orders",
                pipeline="p",
                cron="",
                trigger_type="file",
                watch_path="landing/orders/*.csv",
                params={"target_table": "orders"},
                created_by="eng",
            )
        )
        s.commit()
    r = _Runner()
    seen_patterns: list[str] = []

    def lister(pattern):
        seen_patterns.append(pattern)
        return list(listing)

    sch = Scheduler(r, snapshots=lambda t: {}, lister=lister)
    return control_db, sch, r, listing, seen_patterns


def _params(db, run_id):
    with db.session_scope() as s:
        return s.get(db.PipelineRun, run_id).params


def test_one_run_per_file_in_order_never_overlapping(sensor):
    db, sch, r, listing, patterns = sensor
    sch._check_file_triggers(force=True)
    assert r.submitted == [] and patterns == ["landing/orders/*.csv"]  # baseline: old.csv is not ingested
    listing += [("landing/orders/b.csv", 5.0), ("landing/orders/a.csv", 4.0)]
    sch._check_file_triggers(force=True)
    assert len(r.submitted) == 1
    first = r.submitted[0]
    assert first["trigger"] == "file" and first["user"] == "file:on-orders"
    assert _params(db, first["id"]) == {"target_table": "orders", "source": "landing/orders/a.csv"}
    sch._check_file_triggers(force=True)
    assert len(r.submitted) == 1  # the first run is still queued: b.csv waits
    with db.session_scope() as s:
        assert s.get(db.Schedule, "f1").watch_state["pending"] == ["landing/orders/b.csv"]
    _set_status(db, first["id"], "succeeded")
    sch._check_file_triggers()  # within the interval: no listing, but the queue still drains
    assert len(r.submitted) == 2 and len(patterns) == 3
    assert _params(db, r.submitted[1]["id"])["source"] == "landing/orders/b.csv"
    _set_status(db, r.submitted[1]["id"], "failed")
    sch._check_file_triggers(force=True)
    assert len(r.submitted) == 2  # every file ran exactly once
    with db.session_scope() as s:
        sc = s.get(db.Schedule, "f1")
        assert sc.watch_state["pending"] == [] and sc.last_checked_at is not None


def test_disabled_and_storage_outage(sensor):
    db, sch, r, listing, _ = sensor
    sch._check_file_triggers(force=True)
    with db.session_scope() as s:
        s.get(db.Schedule, "f1").enabled = False
        s.commit()
    listing.append(("landing/orders/new.csv", 9.0))
    sch._check_file_triggers(force=True)
    assert r.submitted == []
    with db.session_scope() as s:
        s.get(db.Schedule, "f1").enabled = True
        s.commit()

    def boom(pattern):
        raise OSError("storage down")

    sch.lister = boom
    sch._check_file_triggers(force=True)  # does not raise, keeps state
    assert r.submitted == []
    with db.session_scope() as s:
        assert s.get(db.Schedule, "f1").watch_state["seen"] == ["landing/orders/old.csv"]


# ------------------------------------------------------------------ API


@pytest.fixture
def client(control_db, monkeypatch):
    from openlakehouse.main import create_app
    from openlakehouse.pipelines import runner as runner_mod
    from openlakehouse.pipelines.base import Param, Pipeline
    from openlakehouse.routers import orchestration
    from openlakehouse.security import current_principal

    class _R:
        pipelines = {
            "ing": Pipeline(
                "ing", "Ingest", "", "test", [], params=[Param("source", "string", None), Param("t", "string", "x")]
            ),
            "p": Pipeline("p", "P", "", "test", [], params=[Param("x", "integer", 1)]),
        }

    monkeypatch.setattr(orchestration, "runner", lambda: _R())
    monkeypatch.setattr(runner_mod, "runner", lambda: _R())
    app = create_app(run_startup=False)
    who = {"p": Principal("eng", "eng", "engineer")}
    app.dependency_overrides[current_principal] = lambda: who["p"]
    tc = TestClient(app)
    tc.who = who
    return tc


def test_api_file_trigger_schedules(client):
    body = {"name": "f1", "pipeline": "ing", "watch_path": "orders/*.csv", "params": {"t": "y"}}
    r = client.post("/api/schedules", json=body)
    assert r.status_code == 201, r.text
    out = r.json()
    assert out["trigger_type"] == "file" and out["watch_path"] == "landing/orders/*.csv"
    assert out["cron"] == "" and out["next_run_at"] is None and out["pending_files"] == 0
    sid = out["id"]

    def create(**kw):
        return client.post("/api/schedules", json={"name": "f2", "pipeline": "ing", **kw}).status_code

    assert create(watch_path="landing/orders/*.csv", cron="* * * * *") == 422  # more than one trigger
    assert create(watch_path="landing/*.csv") == 422  # needs a folder
    assert create(watch_path="landing/../etc/*.csv") == 422
    assert create(watch_path="landing/o*/x.csv") == 422  # wildcard only in the file name
    assert create(watch_path="landing/orders/[ab].csv") == 422
    assert create(watch_path="landing/orders/*.csv", params={"source": "landing/x/y.csv"}) == 422
    r = client.post("/api/schedules", json={"name": "f3", "pipeline": "p", "watch_path": "landing/orders/*.csv"})
    assert r.status_code == 422 and "source" in r.json()["detail"]

    r = client.patch(f"/api/schedules/{sid}", json={"watch_path": "landing/returns/*.jsonl", "params": {"t": "z"}})
    assert (
        r.status_code == 200
        and r.json()["watch_path"] == "landing/returns/*.jsonl"
        and r.json()["params"] == {"t": "z"}
    )
    assert client.patch(f"/api/schedules/{sid}", json={"cron": "* * * * *"}).status_code == 422
    assert client.post(f"/api/schedules/{sid}/trigger").status_code == 422
    c = client.post("/api/schedules", json={"name": "c1", "pipeline": "p", "cron": "0 * * * *"}).json()
    assert client.patch(f"/api/schedules/{c['id']}", json={"watch_path": "landing/a/*.csv"}).status_code == 422
    client.who["p"] = Principal("ana", "ana", "analyst")
    assert client.post("/api/schedules", json={**body, "name": "f9"}).status_code == 403


def test_list_landing_matches_the_glob_in_one_folder(tmp_path, monkeypatch):
    from openlakehouse import landing
    from openlakehouse.config import get_settings
    from openlakehouse.pipelines.scheduler import list_landing
    from pyarrow import fs

    bucket = get_settings().warehouse_bucket
    d = tmp_path / bucket / "landing" / "orders"
    (d / "sub").mkdir(parents=True)
    for name in ("a.csv", "b.CSV", "c.json", "notes.txt", "sub/deep.csv"):
        (d / name).write_text("x")
    monkeypatch.setattr(landing, "platform_s3", lambda: fs.SubTreeFileSystem(str(tmp_path), fs.LocalFileSystem()))
    got = sorted(p for p, _ in list_landing("landing/orders/*.csv"))
    assert got == ["landing/orders/a.csv"]  # case-sensitive glob, not recursive, allowed extensions only
    assert sorted(p for p, _ in list_landing("landing/orders/*")) == [
        "landing/orders/a.csv",
        "landing/orders/b.CSV",
        "landing/orders/c.json",
    ]
    assert list_landing("landing/missing/*.csv") == []
    assert all(mtime > 0 for _, mtime in list_landing("landing/orders/*"))
