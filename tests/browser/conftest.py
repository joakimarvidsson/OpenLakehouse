"""Browser E2E fixtures (Playwright, Chromium). Requires a running stack (./olh up).

OLH_UI_URL   workspace URL, HTTPS (default https://127.0.0.1:8444)
OLH_UI_CA    the local CA certificate exported by ./olh up (.tls/<project>/ca.crt); required (ADR-0024)
OLH_CHROMIUM optional path to a Chromium binary (else Playwright's managed browser)

TLS: the workspace certificate is verified against OLH_UI_CA before the browser starts (chain signature and host
name). Chromium is then told to accept exactly that certificate's public key (--ignore-certificate-errors-spki-list),
so no other certificate is accepted. Python clients use SSL_CERT_FILE=OLH_UI_CA.
"""

from __future__ import annotations

import base64
import hashlib
import os
import socket
import ssl
import uuid
from pathlib import Path
from urllib.parse import urlparse

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from playwright.sync_api import Page, sync_playwright

UI = os.environ.get("OLH_UI_URL", "https://127.0.0.1:8444")
CA_FILE = os.environ.get("OLH_UI_CA", "")
REPORTS = Path(__file__).resolve().parents[2] / "reports"
if CA_FILE:
    # httpx clients in these tests verify the workspace against the local CA. Set it outright: a SSL_CERT_FILE already
    # exported by the host (for example the agent proxy bundle) would otherwise win, and every API call would fail.
    os.environ["SSL_CERT_FILE"] = CA_FILE


def _pinned_spki(ui_url: str, ca_file: str) -> str:
    """Check the workspace certificate chains to the local CA and names the host; return its SPKI pin."""
    if not ca_file:
        raise pytest.UsageError(
            "OLH_UI_CA must point to the CA certificate exported by ./olh up (.tls/<project>/ca.crt)"
        )
    u = urlparse(ui_url)
    probe = ssl.create_default_context()
    probe.check_hostname = False
    probe.verify_mode = ssl.CERT_NONE  # noqa: S501 — only to fetch the certificate; it is verified below
    with socket.create_connection((u.hostname, u.port), timeout=30) as raw:
        with probe.wrap_socket(raw, server_hostname=u.hostname) as s:
            der = s.getpeercert(binary_form=True)
    leaf = x509.load_der_x509_certificate(der)
    ca = x509.load_pem_x509_certificate(Path(ca_file).read_bytes())
    leaf.verify_directly_issued_by(ca)  # raises when the chain does not validate against the local CA
    san = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    names = {str(v) for v in san.get_values_for_type(x509.DNSName)} | {
        str(v) for v in san.get_values_for_type(x509.IPAddress)
    }
    assert u.hostname in names, f"certificate does not name {u.hostname}: {sorted(names)}"
    spki = leaf.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return base64.b64encode(hashlib.sha256(spki).digest()).decode()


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
    tok = httpx.post(
        f"{api}/auth/login", json={"username": os.environ.get("OLH_ADMIN_USER", "admin"), "password": admin_password}
    ).json()["access_token"]
    name, pw = f"ui_viewer_{uuid.uuid4().hex[:6]}", f"pw-{uuid.uuid4().hex}"
    r = httpx.post(
        f"{api}/users",
        headers={"Authorization": f"Bearer {tok}"},
        json={"username": name, "password": pw, "role": "viewer"},
    )
    r.raise_for_status()
    return name, pw


@pytest.fixture(scope="session")
def browser():
    pin = _pinned_spki(UI, CA_FILE)
    with sync_playwright() as p:
        exe = os.environ.get("OLH_CHROMIUM") or (
            "/opt/pw-browsers/chromium" if Path("/opt/pw-browsers/chromium").exists() else None
        )
        args = [f"--ignore-certificate-errors-spki-list={pin}"]
        b = p.chromium.launch(executable_path=exe, args=args) if exe else p.chromium.launch(args=args)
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
