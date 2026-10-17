"""Persistence / restore verification.

With OLH_E2E_FINGERPRINT=<path>: the first run records a fingerprint of the platform's data
(lakehouse tables, catalog snapshots, run history, users); later runs — after a restart, or against
a stack restored from backup — must reproduce it exactly.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

FINGERPRINT_SQL = {
    "silver": "SELECT count(*), round(sum(close), 6), min(trade_date)::VARCHAR, max(trade_date)::VARCHAR "
    "FROM lakehouse.slv_markets.ohlcv_daily",
    "gold": "SELECT count(*), round(sum(coalesce(ret_1d, 0)), 9) FROM lakehouse.gld_markets.fct_daily_features",
    "bronze": "SELECT count(*) FROM lakehouse.brz_markets.ohlcv_raw",
}


def fingerprint(admin) -> dict:
    fp = {k: admin.ok("POST", "/sql/execute", json={"sql": q})["rows"][0] for k, q in FINGERPRINT_SQL.items()}
    gold = admin.ok("GET", "/catalog/tables/gld_markets/fct_daily_features")
    fp["gold_snapshots"] = sorted(s["snapshot_id"] for s in gold["snapshots"])
    fp["gold_current_snapshot"] = gold["current_snapshot_id"]
    runs = admin.ok("GET", "/pipelines/runs", params={"limit": 500})
    fp["succeeded_runs"] = sorted(r["id"] for r in runs if r["status"] == "succeeded")
    fp["users"] = sorted(u["username"] for u in admin.ok("GET", "/users"))
    fp["projects"] = sorted(p["name"] for p in admin.ok("GET", "/projects"))
    # Notebook files live on their own volume (ADR-0019): names and content must survive restart/restore.
    fp["notebooks"] = {
        p: sorted(
            [n["name"], hashlib.sha256(admin.ok("GET", f"/notebooks/{p}/{n['name']}")["source"].encode()).hexdigest()]
            for n in admin.ok("GET", f"/notebooks/{p}")
        )
        for p in fp["projects"]
    }
    # Dashboards and their widgets live in the control-plane database (ADR-0020).
    fp["dashboards"] = sorted([d["name"], d["widget_count"], d["created_by"]] for d in admin.ok("GET", "/dashboards"))
    # Registered models, their aliases and run metrics live in the MLflow database (ADR-0022).
    if admin.ok("GET", "/ml/status")["configured"]:
        fp["models"] = sorted(
            [m["name"], sorted([v["version"], v["aliases"], v["run_id"], v["metrics"]] for v in m["versions"])]
            for m in admin.ok("GET", "/ml/models")
        )
    return fp


def test_platform_state_persists(admin):
    fp = fingerprint(admin)
    assert fp["silver"][0] > 0 and fp["gold"][0] > 0 and fp["succeeded_runs"]
    path = os.environ.get("OLH_E2E_FINGERPRINT")
    if not path:
        pytest.skip("OLH_E2E_FINGERPRINT not set; persistence comparison runs in scripts/acceptance.sh")
    p = Path(path)
    if not p.exists():
        p.write_text(json.dumps(fp, indent=1))
        return
    expected = json.loads(p.read_text())
    assert fp == expected


def test_time_travel_survives(admin):
    gold = admin.ok("GET", "/catalog/tables/gld_markets/fct_daily_features")
    oldest = min(gold["snapshots"], key=lambda s: s["timestamp"])
    r = admin.ok(
        "POST",
        "/sql/execute",
        json={
            "sql": "SELECT count(*) FROM lakehouse.gld_markets.fct_daily_features "
            f"AT (VERSION => {oldest['snapshot_id']})"
        },
    )
    assert r["rows"][0][0] > 0
