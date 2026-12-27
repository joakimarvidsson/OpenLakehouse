"""Record what the tests and the test service answer with: real rows of Epoch AI (CC BY 4.0).

    uv run python domains/aimodels/tests/record.py infra/compose/fixtures/ai_models.zip

All tables with the columns that the pipeline reads. Of the models, those since 2025, those that a test or the
capability index names, and every tenth of the others."""

from __future__ import annotations

import csv
import io
import json
import sys
import zipfile

from openlakehouse_aimodels import source

URL = "https://epoch.ai/data"
MODELS = "ai_models/all_ai_models.csv"


def text(rows: list[dict[str, str]], columns: tuple[str, ...]) -> str:
    out = io.StringIO()
    table = csv.DictWriter(out, columns, extrasaction="ignore", lineterminator="\n")
    table.writeheader()
    table.writerows(rows)
    return out.getvalue()


def main(target: str) -> None:
    with source.client() as http:
        found = dict(source.tables(http, URL))
    named = {r.get("model_group") for r in found["benchmark_data/model_metadata.csv"]}
    found[MODELS] = [
        r
        for i, r in enumerate(found[MODELS])
        if r.get("Publication date", "") >= "2025" or r["Model"] in named or i % 10 == 0
    ]
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for name, rows in found.items():
            z.writestr(
                zipfile.ZipInfo(name, (2026, 12, 27, 0, 0, 0)),
                text(rows, source.COLUMNS.get(name, source.RUN)),
                zipfile.ZIP_DEFLATED,
            )
    print(json.dumps({name: len(rows) for name, rows in found.items()}))


if __name__ == "__main__":
    main(sys.argv[1])
