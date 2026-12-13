"""Regenerate the committed synthetic Numerai-shaped sample (``numerai_synthetic_sample.csv``).

Run from the repository root:

    uv run python domains/numerai/fixtures/generate_fixtures.py

The output is deterministic (fixed seed) and small, and includes injected bad rows so validation tests have
something to reject. Unit tests regenerate the sample and compare bytes, so the committed file cannot drift
from the generator. No real Numerai data is involved.
"""

from __future__ import annotations

from pathlib import Path

import pyarrow.csv as pacsv
from openlakehouse_numerai.synthetic import generate

PARAMS = {"n_stocks": 16, "n_eras": 16, "n_live_eras": 2, "n_features": 8, "seed": 7, "corrupt": True}
OUT = Path(__file__).with_name("numerai_synthetic_sample.csv")


def sample_csv_bytes() -> bytes:
    import io

    buf = io.BytesIO()
    pacsv.write_csv(generate(**PARAMS), buf)
    return buf.getvalue()


if __name__ == "__main__":
    OUT.write_bytes(sample_csv_bytes())
    print(f"wrote {OUT} ({OUT.stat().st_size} bytes)")
