"""Record what the tests and the test service answer with: real documents of the Federal Register.

    uv run python domains/regulations/tests/record.py infra/compose/fixtures/us_regulations.zip

All rules of November 2026, a part of those of November 2025, what presidents signed from 2024 to 2026, all agencies,
and the number of documents in each month."""

from __future__ import annotations

import json
import sys
import zipfile

from openlakehouse_regulations import source

URL = "https://www.federalregister.gov/api/v1"
KEEP = {"rules 2026-11": 1, "rules 2025-11": 4, "presidential 2024": 1, "presidential 2025": 1, "presidential 2026": 1}


def main(target: str) -> None:
    import datetime as dt

    files = {}
    with source.client() as http:
        for part in source.parts(2025, dt.date(2026, 12, 27)):
            if part.name in KEEP:
                files[part.name] = source.documents(http, URL, part)[:: KEEP[part.name]]
        files["agencies"] = [
            {k: a[k] for k in ("id", "name", "short_name", "parent_id", "description", "url")}
            for a in source.agencies(http, URL)
        ]
        for kind in source.COUNTED:
            files[f"counts {kind}"] = {m: {"count": n} for m, n in source.counts(http, URL, kind).items()}
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for name, found in files.items():
            z.writestr(
                zipfile.ZipInfo(f"{name}.json", (2026, 12, 27, 0, 0, 0)), json.dumps(found), zipfile.ZIP_DEFLATED
            )


if __name__ == "__main__":
    main(sys.argv[1])
