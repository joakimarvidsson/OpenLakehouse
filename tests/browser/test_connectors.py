"""Connections and the Ingest data flow driven through the UI against the live stack (ADR-0016).

No external services: the CSV is uploaded to the platform's own landing zone, and the http connection
points at a reserved ``.invalid`` host with a dummy secret.
"""

from __future__ import annotations

import os
import re
import uuid

import httpx
import pytest
from playwright.sync_api import Page, expect

from .conftest import UI, login

ADMIN = os.environ.get("OLH_ADMIN_USER", "admin")

# Deterministic CSV: 7 rows, qty sums to 123.
CSV = b"id,item,qty\n1,apple,10\n2,banana,20\n3,cherry,30\n4,date,15\n5,elder,8\n6,fig,25\n7,grape,15\n"


def _api(admin_password: str) -> httpx.Client:
    tok = httpx.post(f"{UI}/api/auth/login", json={"username": ADMIN, "password": admin_password}).json()[
        "access_token"
    ]
    return httpx.Client(base_url=f"{UI}/api", headers={"Authorization": f"Bearer {tok}"}, timeout=30)


@pytest.fixture
def names(admin_password):
    """Unique names; any connection/schedule left behind by a failed test is deleted via the API."""
    uid = uuid.uuid4().hex[:8]
    n = {"uid": uid, "connection": f"ui-http-{uid}", "schedule": f"ui-ingest-{uid}", "table": f"csv_{uid}"}
    yield n
    with _api(admin_password) as api:
        for s in api.get("/schedules").json():
            if s["name"] == n["schedule"]:
                api.delete(f"/schedules/{s['id']}")
        for c in api.get("/connections").json():
            if c["name"] == n["connection"]:
                api.delete(f"/connections/{c['id']}")


def test_upload_csv_and_ingest_file_to_bronze(page: Page, admin_password, names):
    login(page, ADMIN, admin_password)
    page.get_by_test_id("nav-connections").click()
    page.get_by_test_id("ingest-open").click()
    page.get_by_test_id("ingest-source").select_option("file")

    folder = f"ui_test/{names['uid']}"
    path = f"landing/{folder}/items.csv"
    page.get_by_test_id("landing-folder").fill(folder)
    page.get_by_test_id("landing-upload").set_input_files(
        files=[{"name": "items.csv", "mimeType": "text/csv", "buffer": CSV}]
    )
    expect(page.get_by_test_id("landing-uploaded")).to_contain_text(path)
    expect(page.get_by_test_id("landing-file-list")).to_contain_text(path)
    expect(page.get_by_test_id("ingest-file-source")).to_have_value(path)

    # the namespace gets the brz_ prefix client-side
    page.get_by_test_id("ingest-target-namespace").fill("ui_test")
    page.get_by_test_id("ingest-target-table").fill(names["table"])
    expect(page.get_by_test_id("ingest-target-namespace")).to_have_value("brz_ui_test")
    page.get_by_test_id("ingest-mode").select_option("append")

    # a server-side 422 (path traversal out of landing/) is shown inline and nothing starts
    page.get_by_test_id("ingest-format").select_option("parquet")
    page.get_by_test_id("ingest-file-source").fill("landing/../etc/passwd")
    page.get_by_test_id("ingest-run").click()
    expect(page.get_by_test_id("ingest-error")).to_be_visible()
    expect(page).to_have_url(re.compile(r"/connections"))
    page.get_by_test_id("ingest-file-source").fill(path)
    page.get_by_test_id("ingest-format").select_option("auto")

    page.get_by_test_id("ingest-run").click()
    page.wait_for_url(re.compile(r"/pipelines/runs/"))
    expect(page.get_by_test_id("run-detail-status")).to_have_text(re.compile("succeeded", re.I), timeout=300_000)

    page.get_by_test_id("nav-sql").click()
    editor = page.get_by_test_id("sql-editor").locator(".cm-content")
    editor.click()
    page.keyboard.press("ControlOrMeta+a")
    page.keyboard.press("Delete")
    editor.type(f"SELECT count(*) AS n, sum(qty) AS total_qty FROM lakehouse.brz_ui_test.{names['table']}")
    page.get_by_test_id("sql-run").click()
    expect(page.get_by_test_id("sql-row-count")).to_have_text("1")
    expect(page.get_by_test_id("results-table").locator("tbody tr").first.locator("td")).to_have_text(["1", "7", "123"])


def test_http_connection_secret_is_write_only(page: Page, admin_password, names):
    secret = f"dummy-secret-{uuid.uuid4().hex}"
    name = names["connection"]
    login(page, ADMIN, admin_password)
    page.get_by_test_id("nav-connections").click()

    page.get_by_test_id("connection-name").fill(name)
    page.get_by_test_id("connection-kind").select_option("http")
    page.get_by_test_id("connection-base-url").fill("https://api.example.invalid/v1")
    page.get_by_test_id("connection-auth-type").select_option("api_key")
    page.get_by_test_id("connection-auth-name").fill("X-Api-Key")
    page.get_by_test_id("connection-secret").fill(secret)
    page.get_by_test_id("connection-save").click()
    expect(page.get_by_test_id("connection-saved")).to_contain_text(name)
    expect(page.get_by_test_id("connection-error")).to_have_count(0)

    row = page.locator(f'[data-testid="connection-row"][data-connection-name="{name}"]')
    expect(row).to_be_visible()
    expect(row.get_by_test_id("connection-kind-value")).to_have_text("http")
    expect(row.get_by_test_id("connection-summary")).to_contain_text("https://api.example.invalid/v1")
    expect(row.get_by_test_id("connection-has-secret")).to_have_text("secret set")
    assert secret not in page.content()

    # editing never prefills the secret; after a reload it is not anywhere in the page either
    page.reload()
    row = page.locator(f'[data-testid="connection-row"][data-connection-name="{name}"]')
    row.get_by_test_id("connection-edit").click()
    expect(page.get_by_test_id("connection-secret")).to_have_value("")
    assert secret not in page.content()
    page.get_by_test_id("connection-description").fill("dummy API for the UI test")
    page.get_by_test_id("connection-save").click()  # blank secret keeps the stored one
    expect(page.get_by_test_id("connection-edit-card")).to_have_count(0)
    expect(row).to_contain_text("dummy API for the UI test")
    expect(row.get_by_test_id("connection-has-secret")).to_have_text("secret set")

    # the connectivity test fails on the reserved .invalid host; its message never carries the secret
    row.get_by_test_id("connection-test").click()
    result = row.get_by_test_id("connection-test-result")
    expect(result).to_have_attribute("data-ok", "false", timeout=60_000)
    assert secret not in (result.text_content() or "")

    # a schedule that references the connection blocks deletion with the API's 409 message
    page.get_by_test_id("ingest-open").click()
    page.get_by_test_id("ingest-source").select_option("rest")
    page.get_by_test_id("ingest-rest-connection").select_option(name)
    page.get_by_test_id("ingest-path").fill("/items")
    page.get_by_test_id("ingest-target-namespace").fill("brz_ui_test")
    page.get_by_test_id("ingest-target-table").fill(f"rest_{names['uid']}")
    page.get_by_test_id("ingest-schedule-name").fill(names["schedule"])
    page.get_by_test_id("ingest-cron").fill("0 0 1 1 *")
    page.get_by_test_id("ingest-schedule").click()
    expect(page.get_by_test_id("ingest-scheduled")).to_contain_text(names["schedule"])

    page.once("dialog", lambda d: d.accept())
    row.get_by_test_id("connection-delete").click()
    expect(row.get_by_test_id("connection-row-error")).to_contain_text("used by schedules")

    with _api(admin_password) as api:
        sched = next(s for s in api.get("/schedules").json() if s["name"] == names["schedule"])
        assert sched["params"]["connection"] == name and secret not in str(sched["params"])
        api.delete(f"/schedules/{sched['id']}").raise_for_status()

    page.once("dialog", lambda d: d.accept())
    row.get_by_test_id("connection-delete").click()
    expect(row).to_have_count(0)


def test_viewer_sees_connections_read_only(page: Page, viewer_credentials):
    login(page, *viewer_credentials)
    page.get_by_test_id("nav-connections").click()
    expect(page.get_by_test_id("error-state")).to_have_count(0)
    expect(page.get_by_test_id("ingest-open")).to_have_count(0)
    expect(page.get_by_test_id("connection-form")).to_have_count(0)
    expect(page.get_by_test_id("connection-delete")).to_have_count(0)
