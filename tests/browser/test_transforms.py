"""Transforms page (SQL models, ADR-0026) against the live stack: create a model, preview it, build it.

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
SQL = "SELECT symbol, count(*) AS days FROM lakehouse.gld_markets.fct_daily_features GROUP BY symbol"


@pytest.fixture
def project(admin_password):
    tok = httpx.post(f"{UI}/api/auth/login", json={"username": ADMIN, "password": admin_password}).json()[
        "access_token"
    ]
    api = httpx.Client(base_url=f"{UI}/api", headers={"Authorization": f"Bearer {tok}"}, timeout=60)
    name = f"ui-tf-{uuid.uuid4().hex[:6]}"
    api.post("/projects", json={"name": name, "description": "browser transforms"}).raise_for_status()
    yield {"name": name, "api": api}
    api.close()


def test_create_preview_and_build_a_model(page: Page, admin_password, project):
    login(page, ADMIN, admin_password)
    page.get_by_test_id("nav-transforms").click()
    page.get_by_test_id("transforms-project").select_option(project["name"])
    page.get_by_test_id("model-name").fill("symbol_days")
    page.get_by_test_id("model-sql").fill(SQL)
    page.get_by_test_id("model-tests").fill('[{"type": "unique", "column": "symbol"}]')
    page.get_by_test_id("model-save").click()
    row = page.get_by_test_id("model-row").filter(has_text="symbol_days")
    expect(row).to_have_count(1)
    expect(row).to_contain_text("unique(symbol)")

    page.get_by_test_id("model-preview").click()
    expect(page.get_by_test_id("model-preview-result")).to_contain_text("row(s)")

    page.get_by_test_id("transforms-build-all").click()
    expect(page.get_by_test_id("transforms-run")).to_be_visible()
    REPORTS.mkdir(exist_ok=True)
    page.screenshot(path=str(REPORTS / "browser-transforms.png"), full_page=True)

    api = project["api"]
    runs = api.get("/pipelines/runs", params={"pipeline": "sql_models", "limit": 5}).json()
    run_id = runs[0]["id"]
    for _ in range(120):
        run = api.get(f"/pipelines/runs/{run_id}").json()
        if run["status"] in ("succeeded", "failed"):
            break
        page.wait_for_timeout(1000)
    assert run["status"] == "succeeded", run.get("error")
    ns = "mdl_" + project["name"].replace("-", "_")
    n = api.post("/sql/execute", json={"sql": f"SELECT count(*) FROM lakehouse.{ns}.symbol_days"}).json()["rows"][0][0]
    assert n > 0


def test_undo_a_change_and_bring_back_a_deleted_model(page: Page, admin_password, project):  # ADR-0084
    base = f"/projects/{project['name']}/models"
    project["api"].post(base, json={"name": "undo_me", "sql": "SELECT 1 AS x"}).raise_for_status()
    project["api"].put(f"{base}/undo_me", json={"sql": "SELECT 2 AS x"}).raise_for_status()
    login(page, ADMIN, admin_password)
    page.get_by_test_id("nav-transforms").click()
    page.get_by_test_id("transforms-project").select_option(project["name"])
    page.get_by_test_id("model-select").filter(has_text="undo_me").click()
    expect(page.get_by_test_id("model-sql")).to_have_value("SELECT 2 AS x")
    page.get_by_test_id("history-version").get_by_text("What changed in the SQL").click()
    page.screenshot(path=str(REPORTS / "browser-model-history.png"), full_page=True)
    page.get_by_test_id("history-restore").click()
    expect(page.get_by_test_id("model-sql")).to_have_value("SELECT 1 AS x")

    page.on("dialog", lambda d: d.accept())
    page.get_by_test_id("model-delete").click()
    page.get_by_test_id("deleted-restore").click()
    expect(page.get_by_test_id("model-row").filter(has_text="undo_me")).to_have_count(1)


def test_import_a_folder(page: Page, admin_password, project, tmp_path):
    """The browser gives a chosen folder with the paths of its files (ADR-0087)."""
    root = tmp_path / "checkout" / "lake"
    (root / "models").mkdir(parents=True)
    (root / "models" / "from_git.sql").write_text("SELECT 1 AS n\n")
    (tmp_path / "checkout" / "README.md").write_text("not a model")
    files = project["api"].get(f"/projects/{project['name']}/files").json()["files"]
    (root / "openlakehouse.json").write_text(files["openlakehouse.json"])

    login(page, ADMIN, admin_password)
    page.get_by_test_id("nav-transforms").click()
    page.get_by_test_id("transforms-project").select_option(project["name"])
    page.get_by_test_id("project-import").set_input_files(str(tmp_path / "checkout"))
    expect(page.get_by_test_id("project-import-dialog")).to_contain_text("New: model from_git")
    page.get_by_test_id("project-import-apply").click()
    expect(page.get_by_test_id("model-row").filter(has_text="from_git")).to_have_count(1)
    with page.expect_download() as got:
        page.get_by_test_id("project-export").click()
    assert got.value.suggested_filename.endswith(".zip")
