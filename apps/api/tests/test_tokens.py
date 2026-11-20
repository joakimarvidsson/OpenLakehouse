"""Service accounts and API tokens (ADR-0024): storage, role cap, expiry, revocation, audit, no token reuse."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def env(control_db, monkeypatch):
    from openlakehouse.config import get_settings
    from openlakehouse.db import User, session_scope
    from openlakehouse.main import create_app
    from openlakehouse.security import hash_password, issue_token

    get_settings.cache_clear()
    users, sessions = {}, {}
    with session_scope() as db:
        for role in ("viewer", "analyst", "engineer", "admin"):
            u = User(username=role, display_name=role, role=role, password_hash=hash_password("x" * 12))
            db.add(u)
            db.flush()
            users[role] = u.id
            sessions[role] = issue_token(u)[0]
        db.commit()
    client = TestClient(create_app(run_startup=False))
    yield {"client": client, "sessions": sessions, "users": users}


def _h(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _create_account(env, name="ci-bot", as_role="engineer"):
    r = env["client"].post(
        "/api/service-accounts", json={"name": name, "description": "CI"}, headers=_h(env["sessions"][as_role])
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _mint(env, account_id, role, as_role="engineer", days=None):
    body = {"name": f"{role}-token", "role": role}
    if days is not None:
        body["expires_in_days"] = days
    return env["client"].post(
        f"/api/service-accounts/{account_id}/tokens", json=body, headers=_h(env["sessions"][as_role])
    )


def _token_rows():
    from openlakehouse.db import ApiToken, session_scope

    with session_scope() as db:
        return [{c.name: getattr(t, c.name) for c in ApiToken.__table__.columns} for t in db.query(ApiToken).all()]


def test_token_is_returned_once_and_only_a_salted_hash_is_stored(env):
    acc = _create_account(env)
    r = _mint(env, acc, "viewer")
    assert r.status_code == 201, r.text
    body = r.json()
    secret_token = body["token"]
    assert secret_token.startswith("olh_") and len(secret_token) > 40

    # Listings never repeat the secret, and the stored row contains no plaintext copy of it.
    listing = env["client"].get("/api/tokens", headers=_h(env["sessions"]["engineer"])).text
    assert secret_token not in listing and "secret_hash" not in listing and '"token"' not in listing
    row = _token_rows()[0]
    assert secret_token not in str(row)
    assert secret_token.split("_", 2)[2] not in str(row)
    assert row["salt"] and row["secret_hash"] and row["secret_hash"] != row["salt"]


def test_same_secret_gives_different_stored_hashes(env):
    from openlakehouse.tokens import hash_secret

    assert hash_secret("00" * 16, "s3cret") != hash_secret("11" * 16, "s3cret")
    assert hash_secret("00" * 16, "s3cret") == hash_secret("00" * 16, "s3cret")


def test_viewer_token_reads_but_cannot_write(env):
    acc = _create_account(env)
    token = _mint(env, acc, "viewer").json()["token"]
    assert env["client"].get("/api/projects", headers=_h(token)).status_code == 200
    r = env["client"].post("/api/projects", json={"name": "from-token", "description": ""}, headers=_h(token))
    assert r.status_code == 403, r.text


def test_token_role_cannot_exceed_creator_role(env):
    acc = _create_account(env, as_role="engineer")
    r = _mint(env, acc, "admin", as_role="engineer")
    assert r.status_code == 403, r.text
    assert _mint(env, acc, "engineer", as_role="engineer").status_code == 201
    # Analysts cannot create service accounts or tokens at all.
    r = env["client"].post("/api/service-accounts", json={"name": "nope-acc"}, headers=_h(env["sessions"]["analyst"]))
    assert r.status_code == 403


def test_admin_can_mint_admin_tokens_and_engineer_cannot_see_others(env):
    eng_acc = _create_account(env, name="eng-bot", as_role="engineer")
    adm_acc = _create_account(env, name="adm-bot", as_role="admin")
    assert _mint(env, adm_acc, "admin", as_role="admin").status_code == 201
    eng_rows = env["client"].get("/api/tokens", headers=_h(env["sessions"]["engineer"])).json()
    assert eng_rows == [] or all(r["created_by"] == "engineer" for r in eng_rows)
    assert not any(r["service_account"] == "adm-bot" for r in eng_rows)
    adm_rows = env["client"].get("/api/tokens", headers=_h(env["sessions"]["admin"])).json()
    assert any(r["service_account"] == "adm-bot" for r in adm_rows)
    # Another engineer cannot revoke it (404, not 403, so ids do not leak).
    _mint(env, eng_acc, "viewer", as_role="engineer")
    other = env["client"].post(
        "/api/service-accounts", json={"name": "eng-two"}, headers=_h(env["sessions"]["engineer"])
    )
    assert other.status_code == 201
    adm_tok = [r for r in adm_rows if r["service_account"] == "adm-bot"][0]
    assert (
        env["client"].delete(f"/api/tokens/{adm_tok['id']}", headers=_h(env["sessions"]["engineer"])).status_code == 404
    )
    assert [
        r["service_account"] for r in env["client"].get("/api/tokens", headers=_h(env["sessions"]["engineer"])).json()
    ] == ["eng-bot"]


def test_api_tokens_cannot_manage_tokens(env):
    acc = _create_account(env)
    token = _mint(env, acc, "engineer").json()["token"]
    assert env["client"].get("/api/tokens", headers=_h(token)).status_code == 403
    assert env["client"].post("/api/service-accounts", json={"name": "chain-acc"}, headers=_h(token)).status_code == 403
    assert _mint(env, acc, "viewer", as_role="engineer").status_code == 201  # sessions still can
    r = env["client"].post(
        f"/api/service-accounts/{acc}/tokens", json={"name": "x", "role": "viewer"}, headers=_h(token)
    )
    assert r.status_code == 403


def test_revoked_token_is_401_and_revoke_is_idempotent(env):
    acc = _create_account(env)
    body = _mint(env, acc, "engineer").json()
    token = body["token"]
    assert env["client"].get("/api/projects", headers=_h(token)).status_code == 200
    assert env["client"].delete(f"/api/tokens/{body['id']}", headers=_h(env["sessions"]["engineer"])).status_code == 204
    assert env["client"].get("/api/projects", headers=_h(token)).status_code == 401
    # Revoking again is harmless and does not re-audit.
    assert env["client"].delete(f"/api/tokens/{body['id']}", headers=_h(env["sessions"]["engineer"])).status_code == 204
    row = [
        r
        for r in env["client"].get("/api/tokens", headers=_h(env["sessions"]["engineer"])).json()
        if r["id"] == body["id"]
    ][0]
    assert row["status"] == "revoked" and row["revoked_at"]


def test_disabling_a_service_account_revokes_its_tokens(env):
    acc = _create_account(env)
    token = _mint(env, acc, "viewer").json()["token"]
    assert (
        env["client"].delete(f"/api/service-accounts/{acc}", headers=_h(env["sessions"]["engineer"])).status_code == 204
    )
    assert env["client"].get("/api/projects", headers=_h(token)).status_code == 401
    assert _mint(env, acc, "viewer").status_code == 409


def test_expired_token_is_401(env):
    from openlakehouse.db import ApiToken, session_scope

    acc = _create_account(env)
    body = _mint(env, acc, "engineer", days=1).json()
    assert body["expires_at"]
    assert env["client"].get("/api/projects", headers=_h(body["token"])).status_code == 200
    with session_scope() as db:
        db.get(ApiToken, body["id"]).expires_at = datetime.now(UTC) - timedelta(seconds=1)
        db.commit()
    assert env["client"].get("/api/projects", headers=_h(body["token"])).status_code == 401


def test_expiry_is_bounded(env):
    acc = _create_account(env)
    assert _mint(env, acc, "viewer", days=0).status_code == 422
    assert _mint(env, acc, "viewer", days=366).status_code == 422


def test_role_is_capped_by_the_creator_current_role(env):
    from openlakehouse.db import User, session_scope

    acc = _create_account(env)
    token = _mint(env, acc, "engineer").json()["token"]
    assert (
        env["client"]
        .post("/api/projects", json={"name": "cap-check-1", "description": ""}, headers=_h(token))
        .status_code
        == 201
    )
    with session_scope() as db:
        db.get(User, env["users"]["engineer"]).role = "analyst"
        db.commit()
    assert (
        env["client"]
        .post("/api/projects", json={"name": "cap-check-2", "description": ""}, headers=_h(token))
        .status_code
        == 403
    )


def test_disabled_creator_invalidates_tokens(env):
    from openlakehouse.db import User, session_scope

    acc = _create_account(env)
    token = _mint(env, acc, "viewer").json()["token"]
    with session_scope() as db:
        db.get(User, env["users"]["engineer"]).disabled = True
        db.commit()
    assert env["client"].get("/api/projects", headers=_h(token)).status_code == 401


@pytest.mark.parametrize(
    "bad",
    [
        "olh_",
        "olh_0123456789abcdef",
        "olh_0123456789abcdef_",
        "olh_0123456789abcdeg_wrongsecret",
        "olh_0123456789abcdef-wrongsecret",
        "olh_ffffffffffffffff_definitely-not-issued",
    ],
)
def test_malformed_or_unknown_tokens_are_401(env, bad):
    assert env["client"].get("/api/projects", headers=_h(bad)).status_code == 401


def test_wrong_secret_for_a_real_token_id_is_401(env):
    acc = _create_account(env)
    body = _mint(env, acc, "engineer").json()
    forged = body["token"][:-4] + ("AAAA" if not body["token"].endswith("AAAA") else "BBBB")
    assert env["client"].get("/api/projects", headers=_h(forged)).status_code == 401


def test_token_lifecycle_is_audited(env):
    from openlakehouse.db import AuditEvent, session_scope

    acc = _create_account(env, name="audited-bot")
    body = _mint(env, acc, "viewer").json()
    env["client"].delete(f"/api/tokens/{body['id']}", headers=_h(env["sessions"]["engineer"]))
    env["client"].get("/api/projects", headers=_h(body["token"]))
    with session_scope() as db:
        actions = {(e.action, e.outcome) for e in db.query(AuditEvent).all()}
        details = " ".join(str(e.detail) for e in db.query(AuditEvent).all())
    assert ("service_account.create", "allowed") in actions
    assert ("token.create", "allowed") in actions
    assert ("token.revoke", "allowed") in actions
    assert ("auth.token", "denied") in actions
    assert body["token"] not in details


def test_last_used_is_recorded(env):
    from openlakehouse.db import ApiToken, session_scope

    acc = _create_account(env)
    body = _mint(env, acc, "viewer").json()
    env["client"].get("/api/projects", headers=_h(body["token"]))
    with session_scope() as db:
        assert db.get(ApiToken, body["id"]).last_used_at is not None
