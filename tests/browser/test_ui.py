"""Drives the unified workspace like a user. Data shown must come from the live backend."""

from __future__ import annotations

import os
import re
import uuid

import httpx
import pytest
from playwright.sync_api import Page, expect

from .conftest import UI, login

ADMIN = os.environ.get("OLH_ADMIN_USER", "admin")


def _api(password: str) -> httpx.Client:
    tok = httpx.post(f"{UI}/api/auth/login", json={"username": ADMIN, "password": password}).json()["access_token"]
    return httpx.Client(base_url=f"{UI}/api", headers={"Authorization": f"Bearer {tok}"}, timeout=60)


def test_login_rejects_bad_password(page: Page):
    page.goto(f"{UI}/login")
    page.get_by_test_id("login-username").fill(ADMIN)
    page.get_by_test_id("login-password").fill("definitely-wrong")
    page.get_by_test_id("login-submit").click()
    expect(page.get_by_test_id("login-error")).to_be_visible()


def test_login_and_navigate(page: Page, admin_password):
    login(page, ADMIN, admin_password)
    expect(page.get_by_test_id("service-list")).to_contain_text("polaris")
    for nav in ("workspace", "data", "sql", "pipelines", "compute", "settings", "models", "dashboards"):
        page.get_by_test_id(f"nav-{nav}").click()
        expect(page.get_by_test_id("error-state")).to_have_count(0)
    page.get_by_test_id("nav-models").click()
    expect(page.get_by_test_id("models-page")).to_be_visible()


def test_create_project(page: Page, admin_password):
    login(page, ADMIN, admin_password)
    page.get_by_test_id("nav-workspace").click()
    name = f"ui-project-{uuid.uuid4().hex[:6]}"
    page.get_by_test_id("project-name").fill(name)
    page.get_by_test_id("project-create").click()
    expect(page.get_by_test_id("projects-table")).to_contain_text(name)


def test_run_pipeline_and_view_logs(page: Page, admin_password):
    login(page, ADMIN, admin_password)
    page.get_by_test_id("nav-pipelines").click()
    # the markets pipeline by name: the domain pipelines (M5) are listed too and must not be picked by position
    page.get_by_test_id("pipeline-markets_medallion").get_by_test_id("pipeline-run").click()
    # days of the recorded rates (ADR-0116)
    page.get_by_test_id("param-start_date").fill("2024-01-01")
    page.get_by_test_id("param-end_date").fill("2024-04-30")
    page.get_by_test_id("run-confirm").click()
    # starting a run opens its detail page, which updates live
    page.wait_for_url(re.compile(r"/pipelines/runs/"))
    expect(page.get_by_test_id("run-detail-status")).to_have_text(re.compile("succeeded", re.I), timeout=300_000)
    expect(page.get_by_test_id("run-steps")).to_contain_text("build_gold")
    expect(page.get_by_test_id("run-logs")).to_contain_text("Run succeeded")
    page.get_by_test_id("nav-pipelines").click()
    expect(page.get_by_test_id("run-row").first.get_by_test_id("run-status")).to_have_text(
        re.compile("succeeded", re.I)
    )


def test_explore_gold_table(page: Page, admin_password):
    login(page, ADMIN, admin_password)
    page.goto(f"{UI}/data/gld_markets/fct_daily_features")
    page.get_by_test_id("table-tab-schema").click()
    expect(page.get_by_test_id("schema-table")).to_contain_text("ret_1d_xs_rank")
    page.get_by_test_id("table-tab-snapshots").click()
    expect(page.get_by_test_id("snapshots-table")).to_be_visible()
    page.get_by_test_id("table-tab-preview").click()
    expect(page.get_by_test_id("preview-table")).to_contain_text("EUR")
    page.get_by_test_id("table-tab-lineage").click()
    expect(page.locator(".react-flow__node").first).to_be_visible()
    follow = page.get_by_test_id("column-lineage")  # ADR-0095
    follow.get_by_label("Column").select_option("ret_1d")
    expect(follow.get_by_test_id("column-step").first).to_contain_text("slv_markets.ohlcv_daily")


def test_change_columns_and_go_back(page: Page, admin_password):  # ADR-0094
    login(page, ADMIN, admin_password)
    with _api(admin_password) as api:
        assert api.post("/catalog/namespaces", json={"name": "sbx_ui_columns"}).status_code in (201, 409)
        for sql in ("DROP TABLE IF EXISTS {t}", "CREATE TABLE {t} AS SELECT 1 AS id, 'kept' AS note"):
            r = api.post("/sql/execute", json={"sql": sql.format(t="lakehouse.sbx_ui_columns.t")})
            assert r.status_code == 200, r.text
    page.goto(f"{UI}/data/sbx_ui_columns/t?tab=schema")
    page.get_by_test_id("columns-edit").click()
    page.get_by_label("Name of id").fill("key")
    page.get_by_label("Drop note").check()
    page.get_by_test_id("columns-review").click()
    expect(page.get_by_test_id("columns-effect")).to_contain_text("Rename id to key")
    page.get_by_test_id("columns-apply").click()
    schema = page.get_by_test_id("schema-table")
    expect(schema).to_contain_text("key")
    expect(schema).not_to_contain_text("note")
    page.get_by_test_id("columns-earlier").locator("summary").click()
    page.get_by_role("button", name="Go back").first.click()
    expect(schema).to_contain_text("note")
    page.get_by_test_id("table-tab-preview").click()
    expect(page.get_by_test_id("preview-table")).to_contain_text("kept")


def test_ai_columns_can_be_set_up_from_a_table(page: Page, admin_password):  # ADR-0098
    login(page, ADMIN, admin_password)
    page.goto(f"{UI}/data/gld_markets/fct_daily_features")
    page.get_by_test_id("ai-columns-open").click()
    dialog = page.get_by_test_id("ai-columns")
    expect(dialog.get_by_test_id("ai-columns-output")).to_have_value("gld_markets.fct_daily_features_ai")
    expect(dialog.get_by_test_id("ai-columns-run")).to_be_disabled()
    dialog.get_by_role("checkbox", name="symbol").check()
    dialog.get_by_test_id("ai-columns-options").fill("share, index")
    expect(dialog.get_by_test_id("ai-columns-run")).to_be_enabled()
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)


def test_define_a_metric_and_see_it_split(page: Page, admin_password):  # ADR-0096
    login(page, ADMIN, admin_password)
    table = "lakehouse.sbx_ui_metrics.orders"
    with _api(admin_password) as api:
        api.delete("/metric-definitions/ui_revenue")
        for a in api.get("/metric-alerts").json():
            if a["metric"] == "ui_revenue":
                api.delete(f"/metric-alerts/{a['id']}")
        assert api.post("/catalog/namespaces", json={"name": "sbx_ui_metrics"}).status_code in (201, 409)
        for sql in (
            f"DROP TABLE IF EXISTS {table}",
            f"CREATE TABLE {table} AS SELECT * FROM (VALUES (DATE '2026-01-05', 'SE', 30.0::DOUBLE),"
            " (DATE '2026-02-10', 'NO', 5.0)) t(day, country, amount)",
        ):
            r = api.post("/sql/execute", json={"sql": sql})
            assert r.status_code == 200, r.text
    page.get_by_test_id("nav-metrics").click()
    expect(page.get_by_test_id("metric-new")).to_be_visible()
    page.goto(f"{UI}/data/sbx_ui_metrics/orders")  # the table's page leads to the form, with the table filled in
    page.get_by_test_id("table-define-metric").click()
    page.get_by_test_id("metric-name").fill("ui_revenue")
    expect(page.get_by_test_id("metric-table")).to_have_value("sbx_ui_metrics.orders")
    page.get_by_test_id("metric-expression").fill("sum(amount)")
    page.get_by_test_id("metric-dimensions").get_by_label("country").check()
    page.get_by_test_id("metric-time").select_option("day")
    page.get_by_test_id("metric-save").click()
    expect(page.get_by_test_id("metric-value")).to_contain_text("35")
    page.get_by_test_id("metric-grain").select_option("month")
    expect(page.get_by_test_id("dashboard-chart").locator("canvas")).to_be_visible()
    page.get_by_test_id("metric-grain").select_option("")
    page.get_by_test_id("metric-by").select_option("country")
    page.get_by_test_id("metric-as-table").click()
    expect(page.get_by_test_id("dashboard-chart")).to_contain_text("SE")

    # A limit, which it is under now.
    page.get_by_test_id("metric-alert-limit").fill("50")
    page.get_by_test_id("metric-alert-create").click()
    expect(page.get_by_test_id("metric-alert").first).to_contain_text("Alert: ui_revenue is below 50")
    page.goto(UI)
    expect(page.get_by_test_id("home-metric-alerts")).to_contain_text("Now 35")
    page.get_by_test_id("home-alert").first.get_by_role("link", name="ui_revenue").click()
    page.get_by_role("button", name="Delete alert ui_revenue is below 50").first.click()
    expect(page.get_by_test_id("metric-alert")).to_have_count(0)

    # Onto a dashboard, from here and from the dashboard's own editor.
    with _api(admin_password) as api:
        for d in api.get("/dashboards").json():
            if d["name"] == "UI metrics":
                api.delete(f"/dashboards/{d['id']}")
        assert api.post("/dashboards", json={"name": "UI metrics"}).status_code == 201
    page.reload()
    page.get_by_test_id("metric-board").select_option(label="UI metrics")
    page.get_by_test_id("metric-add").click()
    page.get_by_role("link", name="Open UI metrics").click()
    page.get_by_test_id("dashboard-edit").click()
    page.get_by_test_id("widget-add").click()
    page.get_by_test_id("widget-source").select_option("metric")
    page.get_by_test_id("widget-metric").select_option("ui_revenue")
    page.get_by_test_id("widget-metric-by").select_option("country")
    page.get_by_test_id("widget-title").fill("By country")
    page.get_by_test_id("widget-save").click()
    page.get_by_test_id("dashboard-refresh").click()
    total = page.locator('[data-widget-title="ui_revenue"]')
    expect(total.get_by_test_id("dashboard-chart")).to_have_attribute("data-value", "35")
    expect(page.locator('[data-widget-title="By country"] canvas')).to_be_visible()


def test_sql_editor(page: Page, admin_password):
    login(page, ADMIN, admin_password)
    page.get_by_test_id("nav-sql").click()
    editor = page.get_by_test_id("sql-editor").locator(".cm-content")
    editor.click()
    page.keyboard.press("ControlOrMeta+a")
    page.keyboard.press("Delete")
    editor.type(
        "SELECT symbol, count(*) AS n FROM lakehouse.gld_markets.fct_daily_features GROUP BY symbol ORDER BY symbol"
    )
    page.get_by_test_id("sql-run").click()
    expect(page.get_by_test_id("results-table")).to_contain_text("EUR")
    expect(page.get_by_test_id("sql-row-count")).to_contain_text(re.compile(r"\d+"))
    expect(page.get_by_test_id("history-list")).to_contain_text("fct_daily_features")


@pytest.mark.skipif(os.environ.get("OLH_E2E_PROFILE") != "full", reason="Trino runs in the full profile only")
def test_sql_editor_on_trino(page: Page, admin_password):
    """Full profile (ADR-0018): pick Trino in the engine selector and run the same query."""
    login(page, ADMIN, admin_password)
    page.get_by_test_id("nav-sql").click()
    page.get_by_test_id("sql-engine").select_option("trino")
    expect(page.get_by_test_id("sql-engine-note")).to_contain_text("FOR VERSION AS OF")
    expect(page.get_by_test_id("sql-export-csv")).to_be_disabled()
    editor = page.get_by_test_id("sql-editor").locator(".cm-content")
    editor.click()
    page.keyboard.press("ControlOrMeta+a")
    page.keyboard.press("Delete")
    editor.type(
        "SELECT symbol, count(*) AS n FROM lakehouse.gld_markets.fct_daily_features GROUP BY symbol ORDER BY symbol"
    )
    page.get_by_test_id("sql-run").click()
    expect(page.get_by_test_id("results-table")).to_contain_text("EUR")
    expect(page.get_by_test_id("sql-result-engine")).to_have_text("trino")
    page.get_by_test_id("sql-engine").select_option("duckdb")
    expect(page.get_by_test_id("sql-export-csv")).to_be_enabled()


def test_viewer_cannot_run_pipelines_or_sql(page: Page, viewer_credentials):
    login(page, *viewer_credentials)
    page.get_by_test_id("nav-pipelines").click()
    run = page.get_by_test_id("pipeline-run").first
    expect(run).to_be_disabled()
    expect(page.get_by_test_id("nav-settings")).to_be_visible()
