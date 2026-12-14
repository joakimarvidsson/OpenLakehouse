"""Features page (ADR-0033) against the live stack: create a feature view, build a training set from it.

Needs the Gold tables (scripts/acceptance.sh runs the e2e suite first).
"""

from __future__ import annotations

import os
import uuid

import httpx
import pytest
from playwright.sync_api import Page, expect

from .conftest import REPORTS, UI, login

ADMIN = os.environ.get("OLH_ADMIN_USER", "admin")


@pytest.fixture
def api(admin_password):
    tok = httpx.post(f"{UI}/api/auth/login", json={"username": ADMIN, "password": admin_password}).json()[
        "access_token"
    ]
    client = httpx.Client(base_url=f"{UI}/api", headers={"Authorization": f"Bearer {tok}"}, timeout=60)
    yield client
    client.close()


def test_create_a_view_and_build_a_training_set(page: Page, admin_password, api):
    view, ts = f"ui_mom_{uuid.uuid4().hex[:6]}", f"ui_ts_{uuid.uuid4().hex[:6]}"
    login(page, ADMIN, admin_password)
    page.get_by_test_id("nav-features").click()
    page.get_by_test_id("fv-name").fill(view)
    page.get_by_test_id("fv-table").fill("gld_markets.fct_daily_features")
    page.get_by_test_id("fv-entity").fill("symbol")
    page.get_by_test_id("fv-time").fill("trade_date")
    page.get_by_test_id("fv-features").fill("ret_1d, vol_20d")
    page.get_by_test_id("fv-create").click()
    row = page.get_by_test_id("feature-view-row").filter(has_text=view)
    expect(row).to_have_count(1)
    expect(row).to_contain_text("ret_1d, vol_20d")

    page.get_by_test_id("ts-name").fill(ts)
    page.get_by_test_id("ts-spine").fill("gld_markets.fct_daily_features")
    page.get_by_test_id("ts-labels").fill("target_ret_fwd_5d")
    page.get_by_test_id(f"ts-view-{view}").check()
    page.get_by_test_id("ts-build").click()
    expect(page.get_by_test_id("ts-started")).to_contain_text(f"gld_ml.training_{ts}")
    REPORTS.mkdir(exist_ok=True)
    page.screenshot(path=str(REPORTS / "browser-features.png"), full_page=True)

    run_id = api.get("/pipelines/runs", params={"pipeline": "build_training_set", "limit": 1}).json()[0]["id"]
    for _ in range(180):
        run = api.get(f"/pipelines/runs/{run_id}").json()
        if run["status"] in ("succeeded", "failed"):
            break
        page.wait_for_timeout(1000)
    assert run["status"] == "succeeded", run.get("error")
    page.reload()
    expect(page.get_by_test_id("training-set-row").filter(has_text=f"gld_ml.training_{ts}")).to_have_count(1)
    api.delete(f"/features/views/{view}")
