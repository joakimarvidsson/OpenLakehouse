"""Write the Parquet files inside ``infra/compose/fixtures/numerai_example.json`` from the rows in the same file.

The rows are written by hand in the format of Numerai's files, because Numerai's terms do not allow passing its data on
(ADR-0119). The test server knows no Parquet, so it serves the finished files from there. Run it after changing a row:
``uv run python scripts/numerai_example.py``. A unit test checks that rows and files agree.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

EXAMPLE = Path(__file__).parents[1] / "infra/compose/fixtures/numerai_example.json"


def table(known: dict, name: str) -> pa.Table:
    rows = [dict(zip(known["columns"], r, strict=True)) for r in known["rows"][name]]
    kinds = {"numerai_ticker": pa.string(), "date": pa.string(), "feature_country": pa.string()}
    kinds |= {"feature_old_signal": pa.float32(), "target": pa.float32()}
    schema = pa.schema([(c, kinds.get(c, pa.int8())) for c in known["columns"]])
    return pa.Table.from_pylist(rows, schema=schema)


def parquet(known: dict, name: str, rows_in_a_group: int = 4) -> bytes:
    out = io.BytesIO()
    pq.write_table(table(known, name), out, row_group_size=rows_in_a_group)
    return out.getvalue()


def main() -> None:
    known = json.loads(EXAMPLE.read_text())
    files = {name: parquet(known, name).hex(" ", 32) for name in known["rows"]}
    head = {k: v for k, v in known.items() if k not in ("rows", "files")}
    rows = ",\n".join(
        f"{json.dumps(name)}: [\n" + ",\n".join(json.dumps(r) for r in part) + "\n]"
        for name, part in known["rows"].items()
    )
    body = ",\n".join(f"{json.dumps(k)}: {json.dumps(v)}" for k, v in head.items())
    packed = ",\n".join(f"{json.dumps(k)}: {json.dumps(v)}" for k, v in files.items())
    EXAMPLE.write_text(f'{{\n{body},\n"rows": {{\n{rows}\n}},\n"files": {{\n{packed}\n}}\n}}\n')


if __name__ == "__main__":
    main()
