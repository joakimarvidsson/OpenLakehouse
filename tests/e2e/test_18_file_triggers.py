"""File-arrival triggers (ADR-0031) against the running stack.

A schedule watching ``landing/<folder>/*.csv`` with ``ingest_file``: files already there are the baseline; each
file uploaded afterwards fires exactly one run with ``source`` set to that file, one at a time, and the rows land
in Bronze. A file that does not match the glob fires nothing.
"""

from __future__ import annotations

import time

from .test_04_orchestration import wait_for


def _csv(ids) -> bytes:
    return ("id,amount\n" + "".join(f"{i},{i * 1.5}\n" for i in ids)).encode()


def test_each_new_file_fires_one_ingest_run(users, suffix):
    eng, ana = users["engineer"], users["analyst"]
    folder, ns = f"e2e_files_{suffix}", f"brz_e2e_files_{suffix}"

    def upload(name: str, data: bytes) -> str:
        r = eng.c.post("/files/landing", files={"file": (name, data)}, data={"folder": folder})
        assert r.status_code == 201, r.text
        return r.json()["path"]

    upload("before.csv", _csv(range(1, 4)))  # present at the baseline: never ingested
    sc = eng.ok(
        "POST",
        "/schedules",
        json={
            "name": f"on-files-{suffix}",
            "pipeline": "ingest_file",
            "watch_path": f"landing/{folder}/*.csv",
            "params": {"target_namespace": ns, "target_table": "orders", "mode": "append"},
        },
    )
    try:
        assert sc["trigger_type"] == "file" and sc["next_run_at"] is None
        assert eng.c.post(f"/schedules/{sc['id']}/trigger").status_code == 422
        wait_for(lambda: eng.ok("GET", f"/schedules/{sc['id']}")["last_checked_at"], 120, "the first sensor check")
        assert eng.ok("GET", f"/schedules/{sc['id']}/runs") == []

        p1 = upload("part-1.csv", _csv(range(10, 15)))
        p2 = upload("part-2.csv", _csv(range(20, 23)))
        upload("ignored.json", b'{"id": 99, "amount": 1.0}\n')

        def two_done():
            runs = eng.ok("GET", f"/schedules/{sc['id']}/runs")
            done = [r for r in runs if r["status"] in ("succeeded", "failed")]
            return runs if len(done) == 2 else None

        runs = wait_for(two_done, 300, "both file runs to finish")
        assert sorted(r["params"]["source"] for r in runs) == sorted([p1, p2])
        assert all(r["trigger"] == "file" and r["status"] == "succeeded" for r in runs), runs
        assert all(r["triggered_by"] == f"file:on-files-{suffix}"[:64] for r in runs)
        # One at a time: the second run was created after the first had finished.
        first, second = sorted(runs, key=lambda r: r["created_at"])
        assert second["created_at"] >= first["finished_at"]
        rows = ana.ok("POST", "/sql/execute", json={"sql": f"SELECT id FROM lakehouse.{ns}.orders ORDER BY id"})["rows"]
        assert [r[0] for r in rows] == [10, 11, 12, 13, 14, 20, 21, 22]

        # Nothing new: a later check fires nothing more.
        checked = eng.ok("GET", f"/schedules/{sc['id']}")["last_checked_at"]
        wait_for(lambda: eng.ok("GET", f"/schedules/{sc['id']}")["last_checked_at"] != checked, 120, "a later check")
        time.sleep(5)
        assert len(eng.ok("GET", f"/schedules/{sc['id']}/runs")) == 2
        assert eng.ok("GET", f"/schedules/{sc['id']}")["pending_files"] == 0
    finally:
        eng.ok("DELETE", f"/schedules/{sc['id']}")
