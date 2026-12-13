"""Table-change triggers (ADR-0027) against the running stack.

A schedule watching a source table and the model table it feeds: an INSERT into the source fires one
``sql_models`` run (trigger ``table``) whose output includes the new row; the run's own write to the watched
model table does not fire it again.
"""

from __future__ import annotations

import time

from .test_04_orchestration import wait_for


def sql(api, q: str) -> list[list]:
    return api.ok("POST", "/sql/execute", json={"sql": q})["rows"]


def test_new_snapshot_fires_once_and_own_writes_do_not_loop(users, suffix):
    eng, ana = users["engineer"], users["analyst"]
    project, src_ns = f"trig_{suffix}", f"sbx_trig_{suffix}"
    src = f"lakehouse.{src_ns}.events"
    eng.ok("POST", "/catalog/namespaces", json={"name": src_ns})
    eng.ok("POST", "/sql/execute", json={"sql": f"CREATE TABLE {src} (id BIGINT, v DOUBLE)"})
    eng.ok("POST", "/sql/execute", json={"sql": f"INSERT INTO {src} VALUES (1, 1.0)"})
    eng.ok("POST", "/projects", json={"name": project})
    model = eng.ok(
        "POST", f"/projects/{project}/models", json={"name": "totals", "sql": f"SELECT count(*) AS n FROM {src}"}
    )
    sc = eng.ok(
        "POST",
        "/schedules",
        json={
            "name": f"on-events-{suffix}",
            "pipeline": "sql_models",
            "params": {"project": project},
            "watch_tables": [f"{src_ns}.events", model["table"]],
        },
    )
    try:
        assert sc["trigger_type"] == "table" and sc["next_run_at"] is None
        # Wait for the baseline check, then commit a new snapshot to the source.
        wait_for(lambda: eng.ok("GET", f"/schedules/{sc['id']}")["last_checked_at"], 120, "the first sensor check")
        assert eng.ok("GET", f"/schedules/{sc['id']}/runs") == []
        eng.ok("POST", "/sql/execute", json={"sql": f"INSERT INTO {src} VALUES (2, 2.0)"})

        def fired():
            runs = eng.ok("GET", f"/schedules/{sc['id']}/runs")
            return runs[0] if runs else None

        run = wait_for(fired, 180, "the table trigger to fire")
        assert run["trigger"] == "table" and run["triggered_by"] == f"table:on-events-{suffix}"
        assert eng.wait_run(run["id"])["status"] == "succeeded"
        assert sql(ana, f"SELECT n FROM lakehouse.{model['table']}") == [[2]]

        # The run wrote the watched model table; two more sensor intervals must not fire it again.
        checked = eng.ok("GET", f"/schedules/{sc['id']}")["last_checked_at"]
        wait_for(lambda: eng.ok("GET", f"/schedules/{sc['id']}")["last_checked_at"] != checked, 120, "a later check")
        time.sleep(35)
        assert len(eng.ok("GET", f"/schedules/{sc['id']}/runs")) == 1
    finally:
        eng.ok("DELETE", f"/schedules/{sc['id']}")
