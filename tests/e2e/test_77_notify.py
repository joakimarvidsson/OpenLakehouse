"""A failed run of a schedule is told outside the platform, once, with a link and without the error (ADR-0202)."""

from __future__ import annotations

import os
import time

import httpx

PIPELINE = "markets_medallion"
BAD = {"start_date": "2024-02-01", "end_date": "2024-01-01"}  # the end comes first: refused before anything is written
INBOX = os.environ.get("OLH_E2E_INBOX", "http://synthetic-api:8000/inbox")


def test_a_failed_run_reaches_the_people_outside(admin, users, suffix):
    inbox = f"{INBOX}/{suffix}"
    body = {"name": f"team-{suffix}", "kind": "webhook", "url": inbox, "events": ["run_failed"]}
    assert users["engineer"].c.post("/notify-targets", json=body).status_code == 403
    target = admin.ok("POST", "/notify-targets", json=body)
    schedule = None
    try:
        assert "inbox" not in str(target)
        assert admin.ok("POST", f"/notify-targets/{target['id']}/test") == {"ok": True, "error": None}
        assert [m["type"] for m in httpx.get(inbox).json()] == ["test"]

        schedule = admin.ok(
            "POST",
            "/schedules",
            json={"name": f"fails-{suffix}", "pipeline": PIPELINE, "cron": "* * * * *", "params": BAD},
        )
        deadline = time.time() + 120
        while not (said := httpx.get(inbox).json()[1:]):
            assert time.time() < deadline, "no message about the failed run"
            time.sleep(2)
        run = admin.ok("GET", f"/pipelines/runs/{said[0]['data']['url'].rsplit('/', 1)[1]}")
        assert run["status"] == "failed" and run["pipeline"] == PIPELINE
        assert said[0]["type"] == "run_failed" and PIPELINE in said[0]["data"]["title"]
        assert run["error"] and run["error"] not in str(said)
    finally:
        if schedule:
            admin.c.delete(f"/schedules/{schedule['id']}")
        admin.c.delete(f"/notify-targets/{target['id']}")
