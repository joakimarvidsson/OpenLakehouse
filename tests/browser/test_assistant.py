"""SQL editor "Ask" panel (ADR-0030) against the live stack and the scripted model fixture.

scripts/acceptance.sh configures the assistant (OLH_ASSISTANT_URL) and starts the fixture for the browser suite.
"""

from __future__ import annotations

import os

import pytest
from playwright.sync_api import Page, expect

from .conftest import login

ADMIN = os.environ.get("OLH_ADMIN_USER", "admin")
pytestmark = pytest.mark.skipif(
    not os.environ.get("OLH_ASSISTANT_URL"), reason="the assistant is not configured for this stack"
)


def test_ask_suggests_sql_that_the_user_then_runs(page: Page, admin_password):
    login(page, ADMIN, admin_password)
    page.get_by_test_id("nav-sql").click()
    page.get_by_test_id("sql-side-ask").click()
    page.get_by_test_id("assistant-question").fill("count rows per symbol")
    page.get_by_test_id("assistant-suggest").click()
    expect(page.get_by_test_id("assistant-valid")).to_have_text("checked")
    expect(page.get_by_test_id("assistant-sql")).to_contain_text("lakehouse.gld_markets.fct_daily_features")
    # Nothing ran yet: the suggestion goes into the editor, and the user runs it.
    expect(page.get_by_test_id("results-table")).to_have_count(0)
    page.get_by_test_id("assistant-use").click()
    expect(page.get_by_test_id("sql-editor")).to_contain_text("GROUP BY symbol")
    page.get_by_test_id("sql-run").click()
    expect(page.get_by_test_id("results-table")).to_contain_text("EURUSD")
    page.get_by_test_id("assistant-explain").click()
    expect(page.get_by_test_id("assistant-explanation")).to_contain_text("Counts the rows for each symbol.")


def test_agent_chat_answers_and_only_proposes(page: Page, admin_password):
    """Workspace agent (ADR-0045): the answer comes from a tool call on the live lakehouse."""
    login(page, ADMIN, admin_password)
    page.get_by_test_id("nav-assistant").click()
    page.get_by_test_id("agent-input").fill("How many feature rows?")
    page.get_by_test_id("agent-send").click()
    expect(page.get_by_test_id("agent-assistant")).to_contain_text("lakehouse.gld_markets.fct_daily_features has")
    expect(page.get_by_test_id("agent-steps")).to_contain_text("Used 1 tool")


def test_a_question_from_the_home_page_is_sent_once(page: Page, admin_password):
    """ADR-0112: it is answered right away, and a reload does not ask it again."""
    login(page, ADMIN, admin_password)
    page.get_by_test_id("home-ask-input").fill("How many feature rows?")
    page.get_by_test_id("home-ask-send").click()
    expect(page.get_by_test_id("agent-assistant")).to_contain_text("lakehouse.gld_markets.fct_daily_features has")
    expect(page.get_by_test_id("agent-user")).to_have_text("How many feature rows?")
    page.reload()
    expect(page.get_by_test_id("agent-input")).to_have_value("")
    expect(page.get_by_test_id("agent-user")).to_have_count(0)
