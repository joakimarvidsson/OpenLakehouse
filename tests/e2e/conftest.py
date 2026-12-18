"""Shared fixtures for end-to-end tests against a running stack (``./olh up``).

Run with ``scripts/test-e2e.sh`` which executes them in a container attached to the
``openlakehouse`` network, so service hostnames resolve exactly as they do for the platform.
"""

from __future__ import annotations

import os
import time
import uuid

import httpx
import pytest

# The workspace is reached over HTTPS through the local CA (ADR-0024); httpx verifies against SSL_CERT_FILE.
API = os.environ.get("OLH_E2E_API", "https://web:8443/api")
POLARIS = os.environ.get("OLH_E2E_POLARIS", "http://polaris:8181")
S3 = os.environ.get("OLH_E2E_S3", "rustfs:9000")


def pytest_configure(config):
    config.addinivalue_line("markers", "e2e: requires a running OpenLakehouse stack")


def pytest_collection_modifyitems(items):
    for item in items:
        item.add_marker(pytest.mark.e2e)


class Api:
    def __init__(self, token: str | None = None) -> None:
        self.c = httpx.Client(base_url=API, timeout=300)
        if token:
            self.c.headers["Authorization"] = f"Bearer {token}"

    def __getattr__(self, name):
        return getattr(self.c, name)

    def ok(self, method: str, path: str, **kw):
        r = self.c.request(method, path, **kw)
        assert r.status_code < 300, f"{method} {path} -> {r.status_code}: {r.text[:1000]}"
        return r.json() if r.content and r.headers.get("content-type", "").startswith("application/json") else r

    def wait_run(self, run_id: str, timeout: float = 600) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            run = self.ok("GET", f"/pipelines/runs/{run_id}")
            if run["status"] in ("succeeded", "failed"):
                return run
            time.sleep(2)
        raise AssertionError(f"run {run_id} did not finish in {timeout}s")

    def assert_succeeded(self, run_id: str, timeout: float = 600) -> dict:
        """Wait for a run and fail with its error and last log lines (not just its status) if it did not succeed."""
        run = self.wait_run(run_id, timeout)
        if run["status"] != "succeeded":
            logs = self.ok("GET", f"/pipelines/runs/{run_id}/logs")
            tail = "\n".join(f"  [{e.get('level')}] {e.get('step')}: {e.get('message')}" for e in logs[-15:])
            raise AssertionError(f"run {run_id} {run['status']}: {run.get('error')}\nlast logs:\n{tail}")
        return run


def login(username: str, password: str) -> Api:
    r = httpx.post(f"{API}/auth/login", json={"username": username, "password": password}, timeout=30)
    assert r.status_code == 200, r.text
    return Api(r.json()["access_token"])


@pytest.fixture(scope="session")
def admin() -> Api:
    return login(os.environ.get("OLH_ADMIN_USER", "admin"), os.environ["OLH_ADMIN_PASSWORD"])


@pytest.fixture(scope="session")
def suffix() -> str:
    return uuid.uuid4().hex[:6]


@pytest.fixture(scope="session")
def users(admin: Api, suffix: str) -> dict[str, Api]:
    """One user per role, created through the admin API."""
    out = {"admin": admin}
    for role in ("engineer", "analyst", "viewer"):
        name, pw = f"e2e_{role}_{suffix}", f"pw-{uuid.uuid4().hex}"
        admin.ok("POST", "/users", json={"username": name, "password": pw, "role": role})
        out[role] = login(name, pw)
    return out
