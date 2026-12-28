#!/usr/bin/env python3
"""Release consistency checks and helpers (ADR-0029). Standard library only.

    scripts/release_check.py                 # versions agree, compose images are prefixable
    scripts/release_check.py --tag v0.2.0    # ...and the tag, version and CHANGELOG section match
    scripts/release_check.py --images        # "name context dockerfile" per released image
    scripts/release_check.py --notes 0.2.0   # print the CHANGELOG section for a version

The release workflow (.github/workflows/release.yml) runs the --tag check before building anything,
builds exactly the images that --images lists, and publishes --notes as the release notes.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Images built from this repository: name -> (build context, Dockerfile), both relative to ROOT.
IMAGES: dict[str, tuple[str, str]] = {
    "api": (".", "apps/api/Dockerfile"),
    "web": ("apps/web", "apps/web/Dockerfile"),
    "notebooks": (".", "infra/notebooks/Dockerfile"),
    "mlflow": ("infra/mlflow", "infra/mlflow/Dockerfile"),
    "spark": ("infra/spark", "infra/spark/Dockerfile"),
}

SEMVER = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(-[0-9A-Za-z.-]+)?$")
COMPOSE_FILE = "infra/compose/docker-compose.yml"
OWN_IMAGE = re.compile(r"^\s*image:\s*(\S*openlakehouse\}?/[a-z0-9-]+:\S+)\s*$", re.M)
OWN_IMAGE_REF = re.compile(r"^\$\{OLH_IMAGE_PREFIX:-openlakehouse\}/([a-z0-9-]+):\$\{OLH_VERSION:-dev\}$")


def versions(root: Path = ROOT) -> dict[str, str]:
    """Every place the platform version is written down, keyed by file."""
    found: dict[str, str] = {}
    for path in [root / "pyproject.toml", *sorted(root.glob("*/*/pyproject.toml"))]:
        data = tomllib.loads(path.read_text())
        if "version" in data.get("project", {}):
            found[str(path.relative_to(root))] = data["project"]["version"]
    pkg = root / "apps/web/package.json"
    found[str(pkg.relative_to(root))] = json.loads(pkg.read_text())["version"]
    api = root / "apps/api/src/openlakehouse/__init__.py"
    for init in sorted({api, *root.glob("*/*/src/*/__init__.py")}):
        m = re.search(r'^__version__ = "([^"]+)"', init.read_text(), re.M)
        if m or init == api:
            found[str(init.relative_to(root))] = m.group(1) if m else "<missing>"
    return found


def changelog_section(version: str, root: Path = ROOT) -> str | None:
    """The body of '## [version]' in CHANGELOG.md, or None when there is no such section."""
    text = (root / "CHANGELOG.md").read_text()
    m = re.search(rf"^## \[{re.escape(version)}\][^\n]*\n(.*?)(?=^## \[|\Z)", text, re.M | re.S)
    return m.group(1).strip() if m else None


def compose_images(root: Path = ROOT) -> list[str]:
    """Image references in the compose file that name an OpenLakehouse image."""
    return OWN_IMAGE.findall((root / COMPOSE_FILE).read_text())


def check(tag: str | None = None, root: Path = ROOT) -> list[str]:
    """Return a list of problems; empty means the tree is releasable (for `tag`, when given)."""
    problems: list[str] = []
    found = versions(root)
    distinct = set(found.values())
    if len(distinct) != 1:
        problems.append("versions disagree: " + ", ".join(f"{k}={v}" for k, v in sorted(found.items())))
    version = sorted(distinct)[0] if distinct else ""
    if not SEMVER.match(version):
        problems.append(f"version {version!r} is not semantic (MAJOR.MINOR.PATCH)")

    names: set[str] = set()
    for ref in compose_images(root):
        m = OWN_IMAGE_REF.match(ref)
        if not m:
            want = "${OLH_IMAGE_PREFIX:-openlakehouse}/<name>:${OLH_VERSION:-dev}"
            problems.append(f"{COMPOSE_FILE}: {ref} must be {want}")
        else:
            names.add(m.group(1))
    if names != set(IMAGES):
        problems.append(f"released images {sorted(IMAGES)} differ from compose images {sorted(names)}")
    for name, (context, dockerfile) in IMAGES.items():
        if not (root / context).is_dir() or not (root / dockerfile).is_file():
            problems.append(f"image {name}: missing build context {context} or {dockerfile}")

    if tag is not None:
        if tag != f"v{version}":
            problems.append(f"tag {tag} does not match version v{version}")
        if not changelog_section(version, root):
            problems.append(f"CHANGELOG.md has no non-empty '## [{version}]' section")
    titles = re.findall(r"^## \[([^\]]+)\]", (root / "CHANGELOG.md").read_text(), re.M)
    if twice := sorted({t for t in titles if titles.count(t) > 1}):
        problems.append(f"CHANGELOG.md has more than one section for {', '.join(twice)}")
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--tag", help="release tag to validate, e.g. v0.2.0")
    g.add_argument("--images", action="store_true", help="list released images")
    g.add_argument("--notes", metavar="VERSION", help="print the CHANGELOG section for VERSION")
    args = ap.parse_args(argv)
    if args.images:
        for name, (context, dockerfile) in IMAGES.items():
            print(name, context, dockerfile)
        return 0
    if args.notes:
        section = changelog_section(args.notes)
        if section is None:
            print(f"no CHANGELOG section for {args.notes}", file=sys.stderr)
            return 1
        print(section)
        return 0
    problems = check(args.tag)
    for p in problems:
        print(f"release-check: {p}", file=sys.stderr)
    if not problems:
        print(f"release-check: OK (version {sorted(set(versions().values()))[0]})")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
