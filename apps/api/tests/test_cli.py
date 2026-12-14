"""``openlakehouse-api reset-password`` (recovery runbook, docs/runbook.md)."""

from __future__ import annotations

import io

import pytest


def test_reset_password_enables_ends_sessions_and_refuses_sso(control_db, monkeypatch, capsys):
    from openlakehouse import cli
    from openlakehouse.db import AuditEvent, User, session_scope
    from openlakehouse.security import hash_password, issue_token, principal_from_token, verify_password

    with session_scope() as db:
        admin = User(username="admin", display_name="a", role="admin", password_hash=hash_password("o" * 12))
        sso = User(username="ada", display_name="a", role="viewer", password_hash="!sso", auth_source="oidc")  # noqa: S106
        db.add_all([admin, sso])
        db.commit()
        admin.disabled = True
        db.commit()
        old = issue_token(admin)[0]

    monkeypatch.setattr("sys.stdin", io.StringIO("n" * 14 + "\n"))
    cli.main(["reset-password", "ADMIN"])
    assert "reset" in capsys.readouterr().out
    with session_scope() as db:
        u = db.query(User).filter_by(username="admin").one()
        assert verify_password(u.password_hash, "n" * 14) and not u.disabled
        assert principal_from_token(old, db) is None  # old sessions ended
        assert db.query(AuditEvent).filter_by(action="user.password_reset").count() == 1

    for argv, stdin, msg in (
        (["reset-password", "ada"], "p" * 14, "single sign-on"),
        (["reset-password", "nobody"], "p" * 14, "no user"),
        (["reset-password", "admin"], "short", "at least 12"),
    ):
        monkeypatch.setattr("sys.stdin", io.StringIO(stdin + "\n"))
        with pytest.raises(SystemExit, match=msg):
            cli.main(argv)
