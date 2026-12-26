"""The list of real data (ADR-0128) against the live stack, after the pipelines of the end-to-end suite have run."""

from __future__ import annotations

import os

from playwright.sync_api import Page, expect

from .conftest import login

ADMIN = os.environ.get("OLH_ADMIN_USER", "admin")


def test_a_loaded_source_leads_to_its_dashboard(page: Page, admin_password):
    login(page, ADMIN, admin_password)
    page.get_by_test_id("nav-pipelines").click()
    source = page.get_by_test_id("source-debt_medallion")
    if source.get_by_role("button", name="Load US national debt").count():
        source.get_by_role("button", name="Load US national debt").click()
    expect(source).to_contain_text("loaded", timeout=60_000)
    button = source.get_by_role("button", name="Open the dashboard of US national debt")
    expect(button).to_be_visible(timeout=60_000)
    button.click()
    expect(page.get_by_role("heading", name="US national debt")).to_be_visible()
    expect(page.get_by_text("Debt (trillion dollars)")).to_be_visible()
    page.go_back()
    expect(page.get_by_test_id("source-numerai_medallion").get_by_role("link", name="Terms")).to_be_visible()


def test_a_dashboard_draws_a_map_of_countries(page: Page, admin_password):  # ADR-0133
    wrong: list[str] = []
    page.on("pageerror", lambda e: wrong.append(str(e)))
    login(page, ADMIN, admin_password)
    page.get_by_test_id("nav-pipelines").click()
    source = page.get_by_test_id("source-europe_medallion")
    expect(source).to_be_visible()
    if source.get_by_role("button", name="Load European economies").count():
        source.get_by_role("button", name="Load European economies").click()
    button = source.get_by_role("button", name="Open the dashboard of European economies")
    expect(button).to_be_visible(timeout=60_000)
    button.click()
    chart = page.locator("[data-chart-type=map]")
    chart.scroll_into_view_if_needed()
    expect(chart).to_have_attribute("data-points", "30", timeout=30_000)  # the EU, Iceland, Norway and Switzerland
    expect(chart.locator("canvas")).to_be_visible()
    assert not wrong, wrong
