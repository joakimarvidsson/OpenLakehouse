"""Schedules, backfills and run retries driven through the UI against the live stack."""

from __future__ import annotations

import os
import re
import uuid

import httpx
import pytest
from playwright.sync_api import Page, expect

from .conftest import UI, login

ADMIN = os.environ.get("OLH_ADMIN_USER", "admin")


@pytest.fixture
def schedule_name(admin_password):
    """A unique schedule name; any schedule left behind by a failed test is deleted via the API."""
    name = f"ui-sched-{uuid.uuid4().hex[:6]}"
    yield name
    tok = httpx.post(f"{UI}/api/auth/login", json={"username": ADMIN, "password": admin_password}).json()[
        "access_token"
    ]
    h = {"Authorization": f"Bearer {tok}"}
    for s in httpx.get(f"{UI}/api/schedules", headers=h).json():
        if s["name"] == name:
            httpx.delete(f"{UI}/api/schedules/{s['id']}", headers=h)


def test_schedule_create_toggle_delete(page: Page, admin_password, schedule_name):
    login(page, ADMIN, admin_password)
    page.get_by_test_id("nav-schedules").click()
    expect(page.get_by_test_id("orchestration-scheduler")).to_have_text("up")

    # a bad cron surfaces the API's 422 detail inline
    page.get_by_test_id("schedule-name").fill(schedule_name)
    page.get_by_test_id("schedule-pipeline").select_option("markets_medallion")
    page.get_by_test_id("schedule-cron").fill("every morning")
    page.get_by_test_id("schedule-create").click()
    expect(page.get_by_test_id("schedule-error")).to_contain_text("cron")

    page.get_by_test_id("schedule-cron").fill("0 6 * * *")
    page.get_by_test_id("schedule-timezone").fill("UTC")
    page.get_by_test_id("schedule-retries").fill("1")
    page.get_by_test_id("schedule-create").click()
    expect(page.get_by_test_id("schedule-error")).to_have_count(0)

    row = page.locator(f'[data-testid="schedule-row"][data-schedule-name="{schedule_name}"]')
    expect(row).to_be_visible()
    expect(row).to_contain_text("markets_medallion")
    expect(row.get_by_test_id("schedule-cron-value")).to_have_text("0 6 * * *")
    expect(row).to_contain_text("UTC")
    expect(row.get_by_test_id("schedule-next")).to_contain_text(re.compile(r"in \d+"))
    toggle = row.get_by_test_id("schedule-toggle")
    expect(toggle).to_be_checked()

    toggle.click()
    expect(toggle).not_to_be_checked()
    expect(row.get_by_test_id("schedule-next")).to_have_text("paused")
    page.reload()
    row = page.locator(f'[data-testid="schedule-row"][data-schedule-name="{schedule_name}"]')
    expect(row.get_by_test_id("schedule-toggle")).not_to_be_checked()

    page.once("dialog", lambda d: d.accept())
    row.get_by_test_id("schedule-delete").click()
    expect(row).to_have_count(0)


def test_backfill_by_month_and_retry_a_window(page: Page, admin_password):
    login(page, ADMIN, admin_password)
    page.get_by_test_id("nav-schedules").click()
    page.get_by_test_id("orchestration-tab-backfills").click()
    page.get_by_test_id("backfill-pipeline").select_option("markets_medallion")
    page.get_by_test_id("backfill-start").fill("2024-01-01")
    page.get_by_test_id("backfill-end").fill("2024-02-29")
    page.get_by_test_id("backfill-unit").select_option("month")
    page.get_by_test_id("backfill-create").click()

    created = page.get_by_test_id("backfill-created")
    expect(created).to_contain_text("2 windows")
    bf_id = created.get_attribute("data-backfill-id")
    row = page.locator(f'[data-testid="backfill-row"][data-backfill-id="{bf_id}"]')
    expect(row).to_contain_text("2024-01-01 → 2024-02-29")
    expect(row.get_by_test_id("backfill-status")).to_have_text("succeeded", timeout=300_000)
    expect(row.get_by_test_id("backfill-progress")).to_have_text("2/2")

    # detail lists each window with a link to its run
    row.get_by_test_id("backfill-link").click()
    page.wait_for_url(re.compile(rf"/schedules/backfills/{bf_id}"))
    windows = page.get_by_test_id("backfill-window")
    expect(windows).to_have_count(2)
    expect(windows.nth(1)).to_contain_text("2024-02-01 → 2024-02-29")
    expect(page.get_by_test_id("backfill-window-status")).to_have_text(["succeeded", "succeeded"])
    expect(page.get_by_test_id("backfill-cancel")).to_have_count(0)  # finished backfills cannot be cancelled

    windows.nth(0).get_by_test_id("backfill-window-run").click()
    page.wait_for_url(re.compile(r"/pipelines/runs/"))
    first_url = page.url
    expect(page.get_by_test_id("run-detail-trigger")).to_contain_text("backfill #1")
    expect(page.get_by_test_id("run-detail-attempt")).to_have_text("attempt 1 of 1")
    expect(page.get_by_test_id("run-cancel")).to_have_count(0)

    # retrying a finished run opens the new run, which links back to the one it retries
    page.get_by_test_id("run-retry").click()
    page.wait_for_url(lambda u: u != first_url and "/pipelines/runs/" in u)
    expect(page.get_by_test_id("run-detail-trigger")).to_have_text("manual retry")
    expect(page.get_by_test_id("run-retry-of")).to_have_text(first_url.rsplit("/", 1)[-1])
    expect(page.get_by_test_id("run-detail-status")).to_have_text(re.compile("succeeded", re.I), timeout=300_000)
