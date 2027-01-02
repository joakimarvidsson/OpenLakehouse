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


def _shard(text: str) -> tuple[int, int]:
    part, _, parts = text.partition("/")
    return int(part), int(parts)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="openlakehouse-api")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sv = sub.add_parser("serve")
    sv.add_argument("--host", default=os.environ.get("OLH_API_HOST", "0.0.0.0"))  # noqa: S104 — container
    sv.add_argument("--port", type=int, default=8000)
    sub.add_parser("migrate")
    sub.add_parser("bootstrap")
    sub.add_parser("rotate-catalog-credentials")
    rc = sub.add_parser("rebuild-catalog", help="register the tables again that a lost catalog had (ADR-0182)")
    rc.add_argument("--environment", action="append", default=[], help="only this environment (repeatable)")
    rc.add_argument("--only", action="append", default=[], help="only this schema or schema.table (repeatable)")
    rc.add_argument("--skip", action="append", default=[], help="leave out this schema or schema.table (repeatable)")
    rc.add_argument("--apply", action="store_true", help="register them; without it, they are only listed")
    rp = sub.add_parser("reset-password", help="set a local user's password (read from stdin or a prompt)")
    rp.add_argument("username")
    demo = sub.add_parser("evidence-demo", help="publish and query synthetic account events on a temporary lake")
    demo.add_argument("--input", help="a local JSON array of synthetic events (the output includes these rows)")
    ev = sub.add_parser("eval-agent", help="score the configured model on the workspace agent's tasks (ADR-0055)")
    ev.add_argument("--case", action="append", help="run only this case (repeatable)")
    ev.add_argument("--repeat", type=int, default=1, help="run each case N times")
    ev.add_argument(
        "--all-questions", action="store_true", help="ask every wording of each case, not only the first (ADR-0064)"
    )
    ev.add_argument("--shard", type=_shard, default=(1, 1), help="ask only part I of N of the questions, e.g. 2/4")
    ev.add_argument("--json", dest="json_out", help="also write the full report to this file")
    ev.add_argument("--min-score", type=float, default=0.0, help="exit 1 when the score is below this (0 to 1)")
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
    elif args.cmd == "rebuild-catalog":
        from .lakehouse import rebuild

        try:
            reports = rebuild.run(args.environment, args.only, args.skip, args.apply)
        except ValueError as e:
            raise SystemExit(str(e)) from None
        print(rebuild.format_reports(reports, args.apply))
        if any(r.refused for r in reports):
            raise SystemExit(1)
    elif args.cmd == "evidence-demo":
        import json
        from pathlib import Path

        from . import evidence_demo

        try:
            print(json.dumps(evidence_demo.run(Path(args.input) if args.input else None), indent=2))
        except ValueError as e:
            raise SystemExit(str(e)) from None
    elif args.cmd == "eval-agent":
        from . import evals

        done: list[evals.CaseResult] = []

        def on_result(r: evals.CaseResult) -> None:
            print(f"{'PASS' if r.passed else 'FAIL'}  {r.id:<16} {r.seconds:>6.1f}s  {r.reason}", flush=True)
            done.append(r)
            if args.json_out:  # after every case: a full run takes an hour or more on a CPU and may be stopped
                with open(args.json_out, "w") as f:
                    f.write(evals.dumps(evals.summarise(done)))

        try:
            report = evals.run_suite(
                args.case,
                args.repeat,
                on_result=on_result,
                all_questions=args.all_questions,
                shard=args.shard,
            )
        except ValueError as e:
            raise SystemExit(str(e)) from None
        print(evals.format_report(report).splitlines()[-1])
        if report["score"] < args.min_score:
            raise SystemExit(1)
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
