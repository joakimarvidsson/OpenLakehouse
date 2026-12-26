"""M2 orchestration: retries with back-off, cancellation, cron schedules, backfills, RBAC."""

from __future__ import annotations

import os
import time

PIPELINE = "markets_medallion"
GOOD = {"symbols": 12, "seed": 7}  # seed: a parameter of earlier versions, which stored schedules may still send
# end before start → the Bronze step rejects the window before writing anything.
BAD = {"start_date": "2024-02-01", "end_date": "2024-01-01", "symbols": 3}


def wait_for(fn, timeout: float, what: str, interval: float = 2):
    deadline = time.time() + timeout
    while time.time() < deadline:
        v = fn()
        if v:
            return v
        time.sleep(interval)
    raise AssertionError(f"timed out after {timeout}s waiting for {what}")


def chain(api, root_id: str) -> list[dict]:
    runs = api.ok("GET", "/pipelines/runs", params={"pipeline": PIPELINE, "limit": 200})
    return sorted([r for r in runs if r["id"] == root_id or r["retry_of"] == root_id], key=lambda r: r["attempt"])


def test_failed_run_retries_with_backoff(users):
    eng = users["engineer"]
    first = eng.ok("POST", f"/pipelines/{PIPELINE}/runs", json={"params": BAD, "max_retries": 2, "retry_delay_s": 1})
    assert first["max_retries"] == 2 and first["attempt"] == 1

    def done():
        c = chain(eng, first["id"])
        return c if len(c) == 3 and all(r["status"] == "failed" for r in c) else None

    runs = wait_for(done, 120, "three failed attempts")
    assert [r["attempt"] for r in runs] == [1, 2, 3]
    assert [r["trigger"] for r in runs] == ["manual", "retry", "retry"]
    assert runs[-1]["error"].startswith("ingest_bronze:")
    # Back-off: attempt 3 was not allowed to start before 2s after attempt 2 failed.
    assert runs[2]["not_before"] > runs[1]["finished_at"]
    logs = eng.ok("GET", f"/pipelines/runs/{first['id']}/logs")
    assert any("Retry scheduled" in e["message"] for e in logs)
    time.sleep(3)
    assert len(chain(eng, first["id"])) == 3  # retries exhausted: no fourth attempt
    failing = eng.ok("GET", "/pipelines/failing")
    assert any(f["run_id"] == runs[-1]["id"] and f["failed_runs"] >= 3 for f in failing)
    if os.environ.get("OLH_ASSISTANT_URL"):  # the assistant looks into the last attempt by itself (ADR-0071)

        def explanation():
            return eng.ok("GET", f"/pipelines/runs/{runs[-1]['id']}")["explanation"]

        e = wait_for(explanation, 90, "the assistant's explanation of the failed run")
        assert e["text"].startswith("The run stopped with: ingest_bronze:")
        assert all(eng.ok("GET", f"/pipelines/runs/{r['id']}")["explanation"] is None for r in runs[:2])


def test_pending_retry_can_be_cancelled(users):
    eng = users["engineer"]
    first = eng.ok("POST", f"/pipelines/{PIPELINE}/runs", json={"params": BAD, "max_retries": 1, "retry_delay_s": 600})
    pending = wait_for(
        lambda: next((r for r in chain(eng, first["id"]) if r["attempt"] == 2), None), 60, "queued retry"
    )
    assert pending["status"] == "queued" and pending["not_before"]
    assert users["viewer"].c.post(f"/pipelines/runs/{pending['id']}/cancel").status_code == 403
    cancelled = eng.ok("POST", f"/pipelines/runs/{pending['id']}/cancel")
    assert cancelled["status"] == "cancelled"
    assert all(s["status"] == "skipped" for s in cancelled["steps"])
    assert eng.c.post(f"/pipelines/runs/{pending['id']}/cancel").status_code == 409


def test_manual_retry_of_failed_run(users):
    eng = users["engineer"]
    failed = eng.wait_run(eng.ok("POST", f"/pipelines/{PIPELINE}/runs", json={"params": BAD})["id"])
    assert failed["status"] == "failed"
    again = eng.ok("POST", f"/pipelines/runs/{failed['id']}/retry")
    assert again["retry_of"] == failed["id"] and again["params"] == failed["params"]
    assert eng.wait_run(again["id"])["status"] == "failed"


def test_schedule_validation_and_rbac(users, suffix):
    eng = users["engineer"]
    base = {"name": f"bad-{suffix}", "pipeline": PIPELINE, "cron": "0 6 * * *"}
    assert eng.c.post("/schedules", json={**base, "cron": "61 * * * *"}).status_code == 422
    assert eng.c.post("/schedules", json={**base, "timezone": "Mars/Olympus"}).status_code == 422
    assert eng.c.post("/schedules", json={**base, "pipeline": "nope"}).status_code == 404
    assert eng.c.post("/schedules", json={**base, "params": {"bogus": 1}}).status_code == 422
    assert users["analyst"].c.post("/schedules", json=base).status_code == 403
    assert (
        users["viewer"]
        .c.post("/backfills", json={"pipeline": PIPELINE, "start": "2024-01-01", "end": "2024-01-31"})
        .status_code
        == 403
    )


def test_cron_schedule_fires_and_does_not_overlap(users, suffix):
    eng = users["engineer"]
    params = {**GOOD, "start_date": "2024-01-01", "end_date": "2024-01-31"}
    sc = eng.ok(
        "POST",
        "/schedules",
        json={"name": f"every-minute-{suffix}", "pipeline": PIPELINE, "cron": "* * * * *", "params": params},
    )
    try:
        assert sc["next_run_at"] and sc["enabled"]
        assert users["viewer"].ok("GET", f"/schedules/{sc['id']}")["cron"] == "* * * * *"

        def fired():
            runs = eng.ok("GET", f"/schedules/{sc['id']}/runs")
            return runs[0] if runs else None

        run = wait_for(fired, 90, "the schedule to fire")
        assert run["trigger"] == "schedule" and run["triggered_by"] == f"schedule:every-minute-{suffix}"
        assert run["params"]["end_date"] == "2024-01-31"
        eng.assert_succeeded(run["id"])
        after = eng.ok("GET", f"/schedules/{sc['id']}")
        assert after["last_run_id"] == run["id"] and after["next_run_at"] > run["created_at"]

        # Pausing stops it firing; a manual trigger still runs it.
        paused = eng.ok("PATCH", f"/schedules/{sc['id']}", json={"enabled": False})
        assert paused["enabled"] is False and paused["next_run_at"] is None
        manual = eng.ok("POST", f"/schedules/{sc['id']}/trigger")
        assert eng.c.post(f"/schedules/{sc['id']}/trigger").status_code == 409  # no overlapping runs
        eng.assert_succeeded(manual["id"])
    finally:
        # Always remove it: a live schedule would keep changing data seen by later suites.
        eng.ok("DELETE", f"/schedules/{sc['id']}")
    assert eng.c.get(f"/schedules/{sc['id']}").status_code == 404


def test_backfill_runs_windows_in_order(users):
    eng = users["engineer"]
    bf = eng.ok(
        "POST",
        "/backfills",
        json={"pipeline": PIPELINE, "start": "2024-01-01", "end": "2024-03-29", "unit": "month", "params": GOOD},
    )
    assert bf["total"] == 3 and bf["windows"][1] == ["2024-02-01", "2024-02-29"]

    def finished():
        b = eng.ok("GET", f"/backfills/{bf['id']}")
        return b if b["status"] != "running" else None

    done = wait_for(finished, 600, "backfill to finish", interval=3)
    assert done["status"] == "succeeded", done["error"]
    assert done["completed"] == 3
    runs = done["runs"]
    assert [r["backfill_index"] for r in runs] == [0, 1, 2]
    assert all(r["status"] == "succeeded" and r["trigger"] == "backfill" for r in runs)
    assert [(r["params"]["start_date"], r["params"]["end_date"]) for r in runs] == [tuple(w) for w in bf["windows"]]
    # Windows ran one after another, never concurrently.
    for a, b in zip(runs, runs[1:], strict=False):
        assert a["finished_at"] <= b["started_at"]
    rows = eng.ok(
        "POST",
        "/sql/execute",
        json={
            "sql": "SELECT min(trade_date)::VARCHAR, max(trade_date)::VARCHAR FROM lakehouse.slv_markets.ohlcv_daily"
        },
    )["rows"][0]
    assert rows[0] <= "2024-01-02" and rows[1] >= "2024-03-28"


def test_backfill_rejects_bad_requests(users):
    eng = users["engineer"]
    base = {"pipeline": PIPELINE, "start": "2024-01-01", "end": "2024-01-31"}
    assert eng.c.post("/backfills", json={**base, "start_param": "symbols"}).status_code == 422
    assert eng.c.post("/backfills", json={**base, "end": "2023-01-01"}).status_code == 422
    assert eng.c.post("/backfills", json={**base, "params": {"start_date": "2024-01-01"}}).status_code == 422
    assert (
        eng.c.post("/backfills", json={**base, "start": "2000-01-01", "end": "2024-01-01", "unit": "day"}).status_code
        == 422
    )


def test_orchestration_status(users):
    st = users["viewer"].ok("GET", "/orchestration/status")
    assert st["scheduler_alive"] is True and st["last_error"] is None
    assert st["last_tick"]
