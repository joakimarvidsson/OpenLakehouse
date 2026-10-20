"""Domain applications in the UI (ADR-0023): the Numerai pipelines appear in the pipeline catalog under their domain,
and the refused submission pipeline says so. Uses the same Pipelines page as every other pipeline (no domain-specific
screens). Needs a running stack; the catalog comes from the API's plugin entry points, so no run is required.
"""

from __future__ import annotations

from playwright.sync_api import Page, expect

from .conftest import UI, login


def test_numerai_domain_is_listed_in_the_pipeline_catalog(page: Page, viewer_credentials):
    login(page, *viewer_credentials)
    page.get_by_test_id("nav-pipelines").click()
    page.wait_for_url(f"{UI}/pipelines")
    medallion = page.get_by_test_id("pipeline-numerai_medallion")
    expect(medallion).to_be_visible()
    expect(medallion).to_contain_text("Numerai Classic: raw")
    expect(medallion.get_by_text("numerai", exact=True)).to_be_visible()
    submit = page.get_by_test_id("pipeline-numerai_submit")
    expect(submit).to_contain_text("Numerai Classic: submit predictions (refused)")
    expect(submit.get_by_text("numerai", exact=True)).to_be_visible()
    # a viewer sees the catalog but cannot start a run
    expect(submit.get_by_test_id("pipeline-run")).to_be_disabled()
