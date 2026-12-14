"""``openlakehouse-api`` command: serve | migrate | bootstrap | rotate-catalog-credentials | reset-password."""

from __future__ import annotations

import argparse
import getpass
import os
import sys


def reset_password(username: str, password: str) -> None:
    """Set a local account's password from the host (recovery runbook): enables the account and ends its
    sessions. Refuses single sign-on accounts, whose credentials live in the identity provider."""
    from sqlalchemy import func, select

    from .db import User, session_scope
    from .security import audit, hash_password, revoke_sessions

    if len(password) < 12:
        raise SystemExit("password must be at least 12 characters")
    with session_scope() as db:
        user = db.scalar(select(User).where(func.lower(User.username) == username.lower()))
        if user is None:
            raise SystemExit(f"no user {username!r}")
        if (user.auth_source or "local") != "local":
            raise SystemExit(f"{user.username} signs in with single sign-on; reset it in the identity provider")
        user.password_hash = hash_password(password)
        user.disabled = False
        revoke_sessions(user)
        db.commit()
        audit("user.password_reset", "allowed", None, user.username, "from the host (openlakehouse-api reset-password)")
    print(f"password of {username} reset; its sessions were ended")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="openlakehouse-api")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sv = sub.add_parser("serve")
    sv.add_argument("--host", default=os.environ.get("OLH_API_HOST", "0.0.0.0"))  # noqa: S104 — container
    sv.add_argument("--port", type=int, default=8000)
    sub.add_parser("migrate")
    sub.add_parser("bootstrap")
    sub.add_parser("rotate-catalog-credentials")
    rp = sub.add_parser("reset-password", help="set a local user's password (read from stdin or a prompt)")
    rp.add_argument("username")
    args = ap.parse_args(argv)

    if args.cmd == "serve":
        import uvicorn

        uvicorn.run(
            "openlakehouse.main:app", host=args.host, port=args.port, proxy_headers=True, forwarded_allow_ips="*"
        )
    elif args.cmd == "migrate":
        from .migrate import upgrade

        upgrade()
    elif args.cmd == "bootstrap":
        from .lakehouse.polaris import bootstrap_lakehouse
        from .main import ensure_admin
        from .migrate import upgrade

        upgrade()
        ensure_admin()
        bootstrap_lakehouse()
    elif args.cmd == "rotate-catalog-credentials":
        from .lakehouse.polaris import rotate_service_credentials

        print("rotated:", ", ".join(rotate_service_credentials()))
        print("Restart the api service so engines reconnect with the new secrets; in the full profile also")
        print("restart trino and spark, which read their re-rendered catalog credentials at start.")
    elif args.cmd == "reset-password":
        if sys.stdin.isatty():
            pw = getpass.getpass("new password: ")
            if getpass.getpass("again: ") != pw:
                raise SystemExit("passwords differ")
        else:
            pw = sys.stdin.readline().rstrip("\n")
        reset_password(args.username, pw)


if __name__ == "__main__":
    main()
