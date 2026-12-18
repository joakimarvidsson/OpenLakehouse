#!/usr/bin/env python3
"""Which heavy CI jobs a change needs (ADR-0042). Reads changed paths on stdin, prints GITHUB_OUTPUT lines.

- ``acceptance`` (full stack, ~45 min): any change except documentation-only ones.
- ``arm64`` (every image built under QEMU): only changes to what goes into an image's build: Dockerfiles, locks,
  package manifests, compose/infra files and the workflows themselves. Application code is architecture-neutral
  Python/TypeScript, already exercised on amd64 by acceptance.
"""

from __future__ import annotations

import re
import sys

DOCS = re.compile(r"(^docs/|\.md$|^LICENSE|^NOTICE|^\.github/ISSUE_TEMPLATE/|^\.github/pull_request_template)")
IMAGE_INPUTS = re.compile(
    r"((^|/)Dockerfile[^/]*$|(^|/)\.dockerignore$|(^|/)uv\.lock$|(^|/)package(-lock)?\.json$|(^|/)pyproject\.toml$"
    r"|^infra/|^\.github/workflows/|^scripts/release_check\.py$)"
)


def scope(paths: list[str]) -> dict[str, bool]:
    paths = [p.strip() for p in paths if p.strip()]
    return {
        "acceptance": any(not DOCS.search(p) for p in paths),
        "arm64": any(IMAGE_INPUTS.search(p) for p in paths),
    }


def main() -> int:
    for k, v in scope(sys.stdin.read().splitlines()).items():
        print(f"{k}={'true' if v else 'false'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
