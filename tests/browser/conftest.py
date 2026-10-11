"""Browser E2E fixtures (Playwright, Chromium). Requires a running stack (./olh up).

OLH_UI_URL   web URL (default http://127.0.0.1:8080)
OLH_CHROMIUM optional path to a Chromium binary (else Playwright's managed browser)
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Page, sync_playwright

UI = os.environ.get("OLH_UI_URL", "http://127.0.0.1:8080")
REPORTS = Path(__file__).resolve().parents[2] / "reports"


def pytest_configure(config):
    config.addinivalue_line("markers", "browser: Playwright browser test against a running stack")


def pytest_collection_modifyitems(items):
    for item in items:
        item.add_marker(pytest.mark.browser)


@pytest.fixture(scope="session")
def admin_password() -> str:
    pw = os.environ.get("OLH_ADMIN_PASSWORD")
    if not pw:
        pytest.skip("OLH_ADMIN_PASSWORD not set (source your .env)")
    return pw


@pytest.fixture(scope="session")
def viewer_credentials(admin_password) -> tuple[str, str]:
    api = f"{UI}/api"
    tok = httpx.post(f"{api}/auth/login", json={"username": os.environ.get("OLH_ADMIN_USER", "admin"),
                                                 "password": admin_password}).json()["access_token"]
    name, pw = f"ui_viewer_{uuid.uuid4().hex[:6]}", f"pw-{uuid.uuid4().hex}"
    r = httpx.post(f"{api}/users", headers={"Authorization": f"Bearer {tok}"},
                   json={"username": name, "password": pw, "role": "viewer"})
    r.raise_for_status()
    return name, pw


@pytest.fixture(scope="session")
def browser():
    with sync_playwright() as p:
        exe = os.environ.get("OLH_CHROMIUM") or (
            "/opt/pw-browsers/chromium" if Path("/opt/pw-browsers/chromium").exists() else None)
        b = p.chromium.launch(executable_path=exe) if exe else p.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def page(browser, request) -> Page:
    ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    pg = ctx.new_page()
    pg.set_default_timeout(30_000)
    errors: list[str] = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    yield pg
    REPORTS.mkdir(exist_ok=True)
    pg.screenshot(path=str(REPORTS / f"browser-{request.node.name}.png"), full_page=True)
    ctx.close()
    assert not errors, f"uncaught page errors: {errors}"


def login(page: Page, username: str, password: str) -> None:
    page.goto(f"{UI}/login")
    page.get_by_test_id("login-username").fill(username)
    page.get_by_test_id("login-password").fill(password)
    page.get_by_test_id("login-submit").click()
    page.get_by_test_id("nav-home").wait_for()
