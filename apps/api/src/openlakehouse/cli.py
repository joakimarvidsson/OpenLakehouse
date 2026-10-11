"""``openlakehouse-api`` command: serve | migrate | bootstrap | rotate-catalog-credentials."""

from __future__ import annotations

import argparse
import os


def main() -> None:
    ap = argparse.ArgumentParser(prog="openlakehouse-api")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sv = sub.add_parser("serve")
    sv.add_argument("--host", default=os.environ.get("OLH_API_HOST", "0.0.0.0"))  # noqa: S104 — container
    sv.add_argument("--port", type=int, default=8000)
    sub.add_parser("migrate")
    sub.add_parser("bootstrap")
    sub.add_parser("rotate-catalog-credentials")
    args = ap.parse_args()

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


if __name__ == "__main__":
    main()
