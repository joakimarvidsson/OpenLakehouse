"""Governance and operations (M6 part 1, ADR-0024) against the running stack.

* API tokens: a token is shown once and never listed again; a viewer-scoped token reads but cannot write (403); a
  revoked token gets 401; a token cannot manage tokens; denials and lifecycle are audited.
* TLS front door: plain HTTP on the workspace port redirects to HTTPS and serves no application; HTTPS validates
  against the locally generated CA; TLS 1.2+ only; HSTS on every HTTPS response.
* Scheduled backups: the platform_backup pipeline runs as a recorded pipeline run, a schedule fires it, and the
  archive it writes is downloadable by an admin; backups are encrypted (no plaintext database dump in the archive).
  The restore into an isolated stack is covered by scripts/acceptance.sh (test_03_persistence on the restored stack).
"""

from __future__ import annotations

import os
import ssl
import time
from pathlib import Path

import certifi
import httpx
import pytest

from .conftest import API, Api

WEB_HTTP = os.environ.get("OLH_E2E_WEB_HTTP", "http://web:8080")
WEB_TLS = os.environ.get("OLH_E2E_WEB_TLS", "https://web:8443")
CA_FILE = os.environ.get("OLH_E2E_CA", "/run/olh-tls/ca.crt")
NB_TLS = os.environ.get("OLH_E2E_NOTEBOOKS", "https://web:8081")
ML_TLS = os.environ.get("OLH_E2E_ML_ORIGIN", "https://web:8083")
API_DIRECT = os.environ.get("OLH_E2E_API_DIRECT", "http://api:8000/api")


def _tok_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _make_account(api: Api, name: str) -> str:
    return api.ok("POST", "/service-accounts", json={"name": name, "description": "e2e"})["id"]


def test_token_is_shown_once_and_never_listed_again(users, suffix):
    eng = users["engineer"]
    acc = _make_account(eng, f"e2e-once-{suffix}")
    created = eng.ok("POST", f"/service-accounts/{acc}/tokens", json={"name": "reader", "role": "viewer"})
    secret = created["token"]
    assert secret.startswith("olh_")
    listing = eng.ok("GET", "/tokens")
    assert all("token" not in row for row in listing)
    assert secret not in eng.c.get("/tokens").text
    assert secret not in str(eng.ok("GET", "/service-accounts"))


def test_viewer_token_reads_but_cannot_write(users, suffix):
    eng = users["engineer"]
    acc = _make_account(eng, f"e2e-viewer-{suffix}")
    secret = eng.ok("POST", f"/service-accounts/{acc}/tokens", json={"name": "ro", "role": "viewer"})["token"]
    reader = httpx.Client(base_url=API, timeout=60, headers=_tok_headers(secret))
    assert reader.get("/projects").status_code == 200
    r = reader.post("/projects", json={"name": f"e2e-tok-{suffix}", "description": ""})
    assert r.status_code == 403, r.text


def test_revoked_token_is_401(users, suffix):
    eng = users["engineer"]
    acc = _make_account(eng, f"e2e-revoke-{suffix}")
    created = eng.ok("POST", f"/service-accounts/{acc}/tokens", json={"name": "gone", "role": "engineer"})
    client = httpx.Client(base_url=API, timeout=60, headers=_tok_headers(created["token"]))
    assert client.get("/projects").status_code == 200
    eng.ok("DELETE", f"/tokens/{created['id']}")
    assert client.get("/projects").status_code == 401


def test_token_cannot_be_escalated_and_cannot_manage_tokens(users, suffix):
    eng = users["engineer"]
    acc = _make_account(eng, f"e2e-escalate-{suffix}")
    assert eng.c.post(f"/service-accounts/{acc}/tokens", json={"name": "up", "role": "admin"}).status_code == 403
    secret = eng.ok("POST", f"/service-accounts/{acc}/tokens", json={"name": "eng", "role": "engineer"})["token"]
    tok = httpx.Client(base_url=API, timeout=60, headers=_tok_headers(secret))
    assert tok.get("/tokens").status_code == 403
    assert tok.post("/service-accounts", json={"name": f"e2e-chain-{suffix}"}).status_code == 403


def test_token_lifecycle_is_audited(admin, users, suffix):
    eng = users["engineer"]
    acc = _make_account(eng, f"e2e-audit-{suffix}")
    created = eng.ok("POST", f"/service-accounts/{acc}/tokens", json={"name": "aud", "role": "viewer"})
    eng.ok("DELETE", f"/tokens/{created['id']}")
    httpx.get(f"{API}/projects", headers=_tok_headers(created["token"]), timeout=30)
    rows = admin.ok("GET", "/audit?limit=500")
    actions = {(r["action"], r["outcome"]) for r in rows}
    assert ("token.create", "allowed") in actions
    assert ("token.revoke", "allowed") in actions
    assert ("auth.token", "denied") in actions
    assert created["token"] not in str(rows)


# ------------------------------------------------------------------ TLS front door


def _ctx(tls_min: ssl.TLSVersion = ssl.TLSVersion.TLSv1_2) -> ssl.SSLContext:
    ctx = ssl.create_default_context(cafile=CA_FILE)
    ctx.minimum_version = tls_min
    return ctx


def test_plain_http_redirects_and_does_not_serve_the_app():
    r = httpx.get(f"{WEB_HTTP}/", follow_redirects=False, timeout=30)
    assert r.status_code == 301, r.status_code
    assert r.headers["location"].startswith("https://"), r.headers
    assert "OpenLakehouse" not in r.text
    # The API is not served on plain HTTP through the front door either.
    assert httpx.get(f"{WEB_HTTP}/api/health/live", follow_redirects=False, timeout=30).status_code == 301
    # Plain HTTP sent to the TLS listeners gets an error, never the application.
    for origin in (WEB_TLS.replace("https://", "http://"), NB_TLS.replace("https://", "http://")):
        try:
            resp = httpx.get(f"{origin}/", timeout=30)
            assert resp.status_code >= 400 and "OpenLakehouse" not in resp.text, resp.status_code
        except httpx.HTTPError:
            pass  # connection closed without a response is also "not served"


def test_https_validates_against_the_local_ca():
    r = httpx.get(f"{WEB_TLS}/api/health/live", verify=_ctx(), timeout=30)
    assert r.status_code == 200
    # Without the local CA the chain must not validate. The public trust store is the certifi bundle only: the
    # container's SSL_CERT_FILE points at the local CA, so the default context would trust it.
    public = ssl.create_default_context(cafile=certifi.where())
    with pytest.raises(httpx.ConnectError):
        httpx.get(f"{WEB_TLS}/api/health/live", verify=public, timeout=30)


def test_tls_handshake_uses_tls12_or_newer_and_leaf_is_signed_by_the_ca():
    import socket

    host, port = WEB_TLS.removeprefix("https://").split(":")
    with socket.create_connection((host, int(port)), timeout=30) as raw:
        with _ctx().wrap_socket(raw, server_hostname=host) as s:
            assert s.version() in ("TLSv1.2", "TLSv1.3")
            cert = s.getpeercert()
            assert cert["notAfter"]
    # Legacy protocol versions are refused by the server.
    for legacy in (ssl.TLSVersion.TLSv1, ssl.TLSVersion.TLSv1_1):
        ctx = ssl.create_default_context(cafile=CA_FILE)
        try:
            ctx.minimum_version = legacy
            ctx.maximum_version = legacy
        except ValueError:  # the client itself refuses to speak it: nothing can negotiate it
            continue
        with pytest.raises((ssl.SSLError, OSError)):
            with socket.create_connection((host, int(port)), timeout=30) as raw:
                with ctx.wrap_socket(raw, server_hostname=host):
                    pass


def test_hsts_is_sent_on_every_https_origin():
    for url in (f"{WEB_TLS}/api/health/live", f"{NB_TLS}/healthz", f"{ML_TLS}/healthz"):
        r = httpx.get(url, verify=CA_FILE, timeout=30)
        hsts = r.headers.get("strict-transport-security", "")
        assert "max-age=" in hsts and int(hsts.split("max-age=")[1].split(";")[0]) >= 31536000, (url, hsts)


# ------------------------------------------------------------------ scheduled backups


def test_backup_run_is_recorded_and_archive_is_encrypted(admin):
    run = admin.ok("POST", "/pipelines/platform_backup/runs", json={"params": {}})
    run = admin.wait_run(run["id"], timeout=900)
    assert run["status"] == "succeeded", run
    assert run["trigger"] == "manual"
    steps = [s["name"] for s in run["steps"]]
    assert steps == ["dump_databases", "copy_objects", "copy_notebooks", "write_archive"], steps
    logs = admin.ok("GET", f"/pipelines/runs/{run['id']}/logs")
    assert any("archive" in str(line).lower() for line in logs), logs[:5]

    archives = admin.ok("GET", "/backups")
    mine = [a for a in archives if a["run_id"] == run["id"]]
    assert mine, archives
    blob = admin.c.get(f"/backups/{mine[0]['name']}")
    assert blob.status_code == 200
    data = blob.content
    assert data.startswith(b"OLHBK1\n")
    # No plaintext database dump or tar header is visible in the encrypted archive.
    assert b"PGDMP" not in data and b"ustar" not in data
    assert len(data) > 10_000


def test_scheduled_backup_fires_and_is_logged(admin, suffix):
    sched = admin.ok(
        "POST",
        "/schedules",
        json={
            "pipeline": "platform_backup",
            "name": f"e2e-backup-{suffix}",
            "cron": "* * * * *",
            "timezone": "UTC",
            "params": {},
            "enabled": True,
        },
    )
    try:
        deadline = time.time() + 240
        fired = None
        while time.time() < deadline and fired is None:
            runs = admin.ok("GET", f"/schedules/{sched['id']}/runs")
            fired = next((r for r in runs if r["status"] == "succeeded"), None)
            time.sleep(5)
        assert fired is not None, "scheduled backup did not run within 240 s"
        assert fired["trigger"] == "schedule"
    finally:
        admin.ok("PATCH", f"/schedules/{sched['id']}", json={"enabled": False})
        admin.ok("DELETE", f"/schedules/{sched['id']}")


def test_backup_download_is_admin_only(users, admin):
    names = admin.ok("GET", "/backups")
    if not names:
        pytest.skip("no backup yet (test_backup_run_is_recorded_and_archive_is_encrypted runs first)")
    name = names[0]["name"]
    assert users["engineer"].c.get(f"/backups/{name}").status_code == 403
    assert users["viewer"].c.get(f"/backups/{name}").status_code == 403
    assert httpx.get(f"{API}/backups/{name}", timeout=30).status_code == 401
    assert Path(name).name == name  # no path components in names


def test_backup_names_cannot_traverse(admin):
    for bad in ("..%2Fsecret", "olh-x.tar.gz.enc", "..%2F..%2Fetc%2Fpasswd"):
        # The API itself refuses every such name.
        direct = httpx.get(f"{API_DIRECT}/backups/{bad}", headers=dict(admin.c.headers), timeout=30)
        assert direct.status_code in (400, 404, 422), bad
        # The web origin normalises an encoded slash before routing, so a traversal name is answered with the
        # application shell (HTML) and never with an archive.
        r = admin.c.get(f"/backups/{bad}")
        assert r.status_code in (400, 404, 422) or r.headers.get("content-type", "").startswith("text/html"), bad
        assert "octet-stream" not in r.headers.get("content-type", ""), bad
        assert b"OLHBK1" not in r.content, bad
