"""Dashboards page against the live stack (ADR-0020): template on demand, charts drawn with data, refresh,
a widget built in the UI, and the viewer's read-only view.

Needs the Gold tables (scripts/acceptance.sh runs the e2e suite first).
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
GOLD = "lakehouse.gld_markets.fct_daily_features"

# Count canvas pixels that are not blank: ECharts draws into a <canvas>, so "renders with data" means ink.
INKED_PIXELS = """(el) => {
  const c = el.querySelector('canvas');
  if (!c || !c.width || !c.height) return 0;
  const ctx = c.getContext('2d');
  const d = ctx.getImageData(0, 0, c.width, c.height).data;
  let n = 0;
  for (let i = 3; i < d.length; i += 4) if (d[i] > 0) n++;
  return n;
}"""


@pytest.fixture(scope="module")
def api(admin_password):
    tok = httpx.post(f"{UI}/api/auth/login", json={"username": ADMIN, "password": admin_password}).json()[
        "access_token"
    ]
    c = httpx.Client(base_url=f"{UI}/api", headers={"Authorization": f"Bearer {tok}"}, timeout=120)
    if c.post("/sql/execute", json={"sql": f"SELECT count(*) FROM {GOLD}"}).status_code != 200:
        pytest.skip("Gold tables missing: run the markets_medallion pipeline (the e2e suite does)")
    yield c
    c.close()


def _assert_charts_drawn(page: Page) -> None:
    grid = page.get_by_test_id("dashboard-grid")
    expect(grid.locator("[data-testid=dashboard-widget][data-status=ok]")).to_have_count(7, timeout=180_000)
    charts = grid.locator(
        "[data-testid=dashboard-chart][data-chart-type=line], [data-testid=dashboard-chart][data-chart-type=bar]"
    )
    expect(charts).to_have_count(2)
    for i in range(charts.count()):
        chart = charts.nth(i)
        expect(chart.locator("canvas")).to_have_count(1)
        assert int(chart.get_attribute("data-points") or 0) > 0
        assert chart.evaluate(INKED_PIXELS) > 500, "chart canvas is blank"
    kpis = grid.locator("[data-testid=dashboard-chart][data-chart-type=kpi]")
    expect(kpis).to_have_count(4)
    rows_kpi = grid.locator("[data-widget-title=Rows] [data-testid=dashboard-chart]")
    assert float(rows_kpi.get_attribute("data-value") or 0) > 0
    expect(
        grid.locator("[data-widget-title='Volatility by symbol'] [data-testid=dashboard-chart] tbody tr").first
    ).to_be_visible()


def test_template_dashboard_renders_charts_and_refreshes(page: Page, admin_password, api):
    login(page, ADMIN, admin_password)
    page.get_by_test_id("nav-dashboards").click()
    page.get_by_test_id("dashboard-template-markets-overview").click()
    page.wait_for_url(re.compile(r"/dashboards/[0-9a-f]+$"))
    expect(page.get_by_test_id("dashboard-title")).to_contain_text("Markets overview")
    _assert_charts_drawn(page)

    stamp = page.get_by_test_id("dashboard-refreshed-at")
    expect(stamp).not_to_have_text("Never refreshed")
    before = stamp.get_attribute("title")
    page.wait_for_timeout(1_100)  # timestamps have second resolution
    with page.expect_response(lambda r: re.search(r"/api/dashboards/[0-9a-f]+/refresh$", r.url) is not None) as resp:
        page.get_by_test_id("dashboard-refresh").click()
    assert resp.value.status == 200
    expect(stamp).not_to_have_attribute("title", before or "")
    _assert_charts_drawn(page)

    # a parameter narrows every widget that uses it (bound by the engine, not spliced into SQL)
    symbols = api.post("/sql/execute", json={"sql": f"SELECT DISTINCT symbol FROM {GOLD} ORDER BY 1"}).json()["rows"]
    symbol = symbols[0][0]
    page.get_by_test_id("dashboard-param-symbol").fill(symbol)
    page.get_by_test_id("dashboard-refresh").click()
    expect(page.locator("[data-widget-title=Symbols] [data-testid=dashboard-chart]")).to_have_attribute(
        "data-value", "1", timeout=120_000
    )


def test_build_a_widget_in_the_ui_and_viewer_reads_it(page: Page, browser, admin_password, api, viewer_credentials):
    login(page, ADMIN, admin_password)
    page.get_by_test_id("nav-dashboards").click()
    name = f"UI board {uuid.uuid4().hex[:6]}"
    page.get_by_test_id("dashboard-name").fill(name)
    page.get_by_test_id("dashboard-create").click()
    page.wait_for_url(re.compile(r"/dashboards/[0-9a-f]+$"))
    expect(page.get_by_test_id("dashboard-title")).to_have_text(name)

    page.get_by_test_id("dashboard-edit").click()
    page.get_by_test_id("widget-add").click()
    page.get_by_test_id("widget-title").fill("Rows per symbol")
    page.get_by_test_id("widget-sql").fill(f"SELECT symbol, count(*) AS n FROM {GOLD} GROUP BY symbol ORDER BY symbol")
    page.get_by_test_id("widget-type").select_option("bar")
    page.get_by_test_id("widget-x").fill("symbol")
    page.get_by_test_id("widget-y").fill("n")
    page.get_by_test_id("widget-save").click()
    widget = page.locator("[data-testid=dashboard-widget][data-widget-title='Rows per symbol']")
    expect(widget).to_have_count(1)
    page.get_by_test_id("dashboard-refresh").click()
    expect(widget).to_have_attribute("data-status", "ok", timeout=120_000)
    chart = widget.get_by_test_id("dashboard-chart")
    expect(chart).to_have_attribute("data-chart-type", "bar")
    expect(chart.locator("canvas")).to_have_count(1)
    assert int(chart.get_attribute("data-points") or 0) > 0
    assert chart.evaluate(INKED_PIXELS) > 200
    url = page.url

    # the viewer sees the cached chart but has no refresh or edit controls
    vname, vpw = viewer_credentials
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    try:
        vp = ctx.new_page()
        vp.set_default_timeout(30_000)
        login(vp, vname, vpw)
        vp.goto(url)
        vwidget = vp.locator("[data-testid=dashboard-widget][data-widget-title='Rows per symbol']")
        expect(vwidget).to_have_attribute("data-status", "ok")
        expect(vwidget.get_by_test_id("dashboard-chart").locator("canvas")).to_have_count(1)
        expect(vp.get_by_test_id("dashboard-refresh")).to_have_count(0)
        expect(vp.get_by_test_id("dashboard-edit")).to_have_count(0)
    finally:
        ctx.close()
