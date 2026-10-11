"""Notebooks page and the marimo editor on the notebook origin, against the live stack (ADR-0019).

Needs the Gold tables (scripts/acceptance.sh runs the e2e suite first).
"""

from __future__ import annotations

import os
import re
import uuid

import httpx
import pytest
from playwright.sync_api import Page, expect

from .conftest import REPORTS, UI, login

ADMIN = os.environ.get("OLH_ADMIN_USER", "admin")


@pytest.fixture
def project(admin_password):
    tok = httpx.post(f"{UI}/api/auth/login", json={"username": ADMIN, "password": admin_password}).json()[
        "access_token"
    ]
    api = httpx.Client(base_url=f"{UI}/api", headers={"Authorization": f"Bearer {tok}"}, timeout=60)
    name = f"ui-nb-{uuid.uuid4().hex[:6]}"
    api.post("/projects", json={"name": name, "description": "browser notebooks"}).raise_for_status()
    gold = api.post("/sql/execute", json={"sql": "SELECT count(*) FROM lakehouse.gld_markets.fct_daily_features"})
    gold.raise_for_status()
    yield {"name": name, "gold_rows": gold.json()["rows"][0][0]}
    api.close()


def test_create_open_and_render_template_notebook(page: Page, admin_password, project):
    login(page, ADMIN, admin_password)
    page.get_by_test_id("nav-notebooks").click()
    page.get_by_test_id("notebook-project").select_option(project["name"])
    page.get_by_test_id("notebook-name").fill("gold_features")
    page.get_by_test_id("notebook-template").select_option("gold-features")
    page.get_by_test_id("notebook-create").click()
    row = page.get_by_test_id("notebook-row").filter(has_text="gold_features")
    expect(page.get_by_test_id("notebooks-table")).to_be_visible()
    expect(row).to_have_count(1)

    with page.context.expect_page(timeout=60_000) as popup:
        row.get_by_test_id("notebook-open").click()
    nb = popup.value
    nb.set_default_timeout(120_000)
    nb.wait_for_load_state()
    assert re.search(r":\d+/notebooks/\?file=", nb.url) and ":8080/" not in nb.url, nb.url
    # marimo runs the notebook on open (auto_instantiate) in a kernel that acts as the signed-in user
    t = 180_000
    expect(nb.get_by_text(f"{project['gold_rows']} rows in", exact=False).first).to_be_visible(timeout=t)
    expect(nb.get_by_text("role engineer", exact=False).first).to_be_visible(timeout=t)
    # the table widget and the Altair chart render
    expect(nb.locator("marimo-table").first).to_be_attached(timeout=t)
    expect(nb.locator("marimo-vega").first).to_be_attached(timeout=t)
    expect(nb.locator("marimo-vega canvas, marimo-vega svg").first).to_be_visible(timeout=t)
    nb.locator("marimo-vega").first.scroll_into_view_if_needed()
    REPORTS.mkdir(exist_ok=True)
    nb.screenshot(path=str(REPORTS / "browser-notebook-editor.png"))
    nb.close()

    # headless run from the page, as the same user
    row.get_by_test_id("notebook-run").click()
    result = page.get_by_test_id("notebook-run-result")
    expect(result).to_have_attribute("data-ok", "true", timeout=120_000)
    expect(result.locator("tr[data-var='row_count']")).to_contain_text(str(project["gold_rows"]))

    # delete
    page.once("dialog", lambda d: d.accept())
    row.get_by_test_id("notebook-delete").click()
    expect(page.get_by_test_id("notebook-row").filter(has_text="gold_features")).to_have_count(0)


def test_viewer_can_run_but_not_open_or_edit(page: Page, admin_password, viewer_credentials, project):
    tok = httpx.post(f"{UI}/api/auth/login", json={"username": ADMIN, "password": admin_password}).json()[
        "access_token"
    ]
    httpx.post(
        f"{UI}/api/notebooks/{project['name']}",
        headers={"Authorization": f"Bearer {tok}"},
        json={"name": "shared", "template": "gold-features"},
        timeout=60,
    ).raise_for_status()
    login(page, *viewer_credentials)
    page.get_by_test_id("nav-notebooks").click()
    page.get_by_test_id("notebook-project").select_option(project["name"])
    row = page.get_by_test_id("notebook-row").filter(has_text="shared")
    expect(row).to_have_count(1)
    expect(row.get_by_test_id("notebook-open")).to_have_count(0)
    expect(row.get_by_test_id("notebook-delete")).to_have_count(0)
    expect(page.get_by_test_id("notebook-create")).to_have_count(0)
    row.get_by_test_id("notebook-run").click()
    result = page.get_by_test_id("notebook-run-result")
    # viewers may not run SQL: the notebook's first query is refused by the API with their role
    expect(result).to_have_attribute("data-ok", "false", timeout=120_000)
    expect(page.get_by_test_id("notebook-run-error").first).to_contain_text("403")
