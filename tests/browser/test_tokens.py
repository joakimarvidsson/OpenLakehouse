"""API tokens page (ADR-0024) and the MCP server (ADR-0025) driven from the workspace like a user."""

from __future__ import annotations

import os
import uuid

import httpx
from playwright.sync_api import Page, expect

from .conftest import UI, login

ADMIN = os.environ.get("OLH_ADMIN_USER", "admin")


def test_create_token_connect_mcp_and_revoke(page: Page, admin_password):
    login(page, ADMIN, admin_password)
    page.get_by_test_id("nav-settings").click()
    page.get_by_test_id("settings-tab-tokens").click()
    name = f"ui-assistant-{uuid.uuid4().hex[:6]}"
    page.get_by_test_id("service-account-name").fill(name)
    page.get_by_test_id("service-account-create").click()
    expect(page.get_by_test_id("service-accounts-table")).to_contain_text(name)

    page.get_by_test_id("token-account").select_option(label=name)
    page.get_by_test_id("token-name").fill("mcp")
    page.get_by_test_id("token-role").select_option("analyst")
    page.get_by_test_id("token-create").click()
    secret = page.get_by_test_id("token-secret").inner_text().strip()
    assert secret.startswith("olh_")
    expect(page.get_by_test_id("token-mcp-command")).to_contain_text(f"{UI}/api/mcp")

    mcp = httpx.Client(timeout=60, headers={"Authorization": f"Bearer {secret}"})
    init = mcp.post(
        f"{UI}/api/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
    )
    assert init.status_code == 200, init.text
    tools = mcp.post(f"{UI}/api/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}).json()
    assert "run_sql" in {t["name"] for t in tools["result"]["tools"]}

    page.get_by_test_id("token-dismiss").click()
    expect(page.get_by_test_id("token-secret")).to_have_count(0)
    row = page.locator("[data-testid^=token-row-]").filter(has_text=name)
    row.get_by_role("button", name="Revoke").click()
    expect(row).to_contain_text("revoked")
    assert mcp.post(f"{UI}/api/mcp", json={"jsonrpc": "2.0", "id": 3, "method": "ping"}).status_code == 401
