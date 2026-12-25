"""Projects in Git from the command line::

    python -m openlakehouse_sdk export <project> <folder> [--prune]
    python -m openlakehouse_sdk import <project> <folder> [--apply]

Connects as ``Client()`` does: OLH_URL with OLH_TOKEN, OLH_TOKEN_FILE, or OLH_USER and OLH_PASSWORD.
"""

from __future__ import annotations

import argparse
import sys

import httpx

from .client import ApiError, Client

SIGN = {"create": "+", "update": "~", "only_here": "!"}


def main(argv: list[str] | None = None, client: Client | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m openlakehouse_sdk", description="Keep a project's files in Git")
    sub = ap.add_subparsers(dest="command", required=True)
    ex = sub.add_parser("export", help="write the SQL models and dashboards of a project to a folder")
    ex.add_argument("--prune", action="store_true", help="delete files of models and dashboards that are gone")
    im = sub.add_parser("import", help="show what a folder would change in a project")
    im.add_argument("--apply", action="store_true", help="also make these changes")
    for p in (ex, im):
        p.add_argument("project")
        p.add_argument("folder")
    a = ap.parse_args(argv)
    try:
        c = client or Client()
        if a.command == "export":
            done = c.export_project(a.project, a.folder, prune=a.prune)
            print(f"{len(done['written'])} files written to {a.folder}")
            for path in done["left_over"]:
                print(f"{'deleted' if a.prune else 'no longer in the project (--prune deletes it)'}: {path}")
            return 0
        res = c.import_project(a.project, a.folder, apply=a.apply)
    except (ApiError, OSError, ValueError, httpx.HTTPError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    shown = [x for x in res["changes"] if x["action"] != "unchanged"]
    for x in shown:
        note = "not in the folder, left alone" if x["action"] == "only_here" else ", ".join(x["changes"])
        print(f"{SIGN[x['action']]} {x['kind']} {x['name']}" + (f" ({note})" if note else ""))
    for path in res["ignored"]:
        print(f"? {path} (not used)")
    n = sum(x["action"] != "only_here" for x in shown)
    count = f"{n} change{'' if n == 1 else 's'}"
    print(f"{count} made" if res["applied"] else f"{count} to make" + (" (--apply makes them)" if n else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
