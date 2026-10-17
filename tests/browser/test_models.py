"""Models page and the MLflow UI on the ML origin, against the live stack (ADR-0022).

Trains two small versions of a fresh model through the API (needs the Gold tables; scripts/acceptance.sh runs
the e2e suite first), then: the page lists them with metrics, compares their runs, an admin promotes one to
@champion, MLflow opens in its own tab on the ML origin, and a viewer sees no promote button.
"""

from __future__ import annotations

import os
import re
import time
import uuid

import httpx
import pytest
from playwright.sync_api import Page, expect

from .conftest import REPORTS, UI, login

ADMIN = os.environ.get("OLH_ADMIN_USER", "admin")


def _api(admin_password: str) -> httpx.Client:
    tok = httpx.post(f"{UI}/api/auth/login", json={"username": ADMIN, "password": admin_password}).json()[
        "access_token"
    ]
    return httpx.Client(base_url=f"{UI}/api", headers={"Authorization": f"Bearer {tok}"}, timeout=120)


def _train(api: httpx.Client, params: dict) -> None:
    r = api.post("/pipelines/train_tabular/runs", json={"params": params})
    r.raise_for_status()
    rid = r.json()["id"]
    deadline = time.time() + 600
    while time.time() < deadline:
        run = api.get(f"/pipelines/runs/{rid}").json()
        if run["status"] in ("succeeded", "failed"):
            assert run["status"] == "succeeded", run["error"]
            return
        time.sleep(2)
    raise AssertionError("training did not finish")


@pytest.fixture(scope="module")
def model(admin_password) -> str:
    name = f"ui_ml_{uuid.uuid4().hex[:6]}"
    with _api(admin_password) as api:
        _train(api, {"model_name": name, "model_family": "sklearn-linear", "hyperparams": "{}"})
        _train(api, {"model_name": name, "model_family": "random-forest", "hyperparams": '{"n_estimators": 20}'})
    return name


def test_models_page_compare_and_promote(page: Page, admin_password, model):
    login(page, ADMIN, admin_password)
    page.get_by_test_id("nav-models").click()
    expect(page.get_by_test_id("models-page")).to_be_visible()
    table = page.get_by_test_id("models-table")
    expect(table).to_be_visible(timeout=30_000)
    rows = table.locator(f"[data-testid='model-row'][data-model='{model}']")
    expect(rows).to_have_count(2)
    v1 = table.locator(f"[data-testid='model-row'][data-model='{model}'][data-version='1']")
    v2 = table.locator(f"[data-testid='model-row'][data-model='{model}'][data-version='2']")
    expect(v2).to_have_attribute("data-aliases", "challenger")
    expect(v1).to_contain_text("sklearn-linear")
    expect(v2).to_contain_text("random-forest")

    # compare the two runs
    v1.get_by_test_id("model-compare-select").check()
    v2.get_by_test_id("model-compare-select").check()
    cmp = page.get_by_test_id("runs-compare")
    expect(cmp).to_be_visible(timeout=30_000)
    expect(cmp.locator("tr[data-metric='test_rmse']")).to_be_visible()
    expect(page.get_by_test_id("runs-compare-params")).to_contain_text("model_family")

    # promote v1 to champion (confirm dialog)
    page.once("dialog", lambda d: d.accept())
    v1.get_by_test_id("model-promote").click()
    expect(v1).to_have_attribute("data-aliases", "champion", timeout=30_000)
    expect(v1.get_by_test_id("model-alias")).to_have_text("@champion")
    expect(v1.get_by_test_id("model-promote")).to_have_count(0)  # already champion
    REPORTS.mkdir(exist_ok=True)
    page.screenshot(path=str(REPORTS / "browser-models.png"), full_page=True)

    # MLflow opens in its own tab on the ML origin, signed in by the platform session (cookie)
    with page.context.expect_page(timeout=60_000) as popup:
        page.get_by_test_id("mlflow-open").click()
    ui = popup.value
    # the tab opens blank (popup blockers) and moves to the ML origin once the cookie is set
    ui.wait_for_url(re.compile(r":\d+/mlflow/"), timeout=60_000)
    assert ":8080/" not in ui.url, ui.url
    expect(ui.get_by_text(model).first).to_be_visible(timeout=60_000)
    ui.screenshot(path=str(REPORTS / "browser-mlflow.png"))
    ui.close()


def test_viewer_sees_models_but_cannot_promote(page: Page, viewer_credentials, model):
    login(page, *viewer_credentials)
    page.get_by_test_id("nav-models").click()
    rows = page.locator(f"[data-testid='model-row'][data-model='{model}']")
    expect(rows).to_have_count(2, timeout=30_000)
    expect(page.get_by_test_id("model-promote")).to_have_count(0)
    expect(page.get_by_text("requires the engineer role")).to_be_visible()
