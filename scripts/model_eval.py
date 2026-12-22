"""Score a local model on the agent's cases without the platform (ADR-0075), used by .github/workflows/model-eval.yml.

    uv run python scripts/model_eval.py run --shard 1/4 --json part-1.json   # any argument of `eval-agent`
    uv run python scripts/model_eval.py report --json all.json part-*.json   # merges parts, prints Markdown

The model comes from OLH_ASSISTANT_URL and OLH_ASSISTANT_MODEL. The control database is a throw-away SQLite file.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path


def run(args: list[str]) -> None:
    from sqlalchemy import BigInteger
    from sqlalchemy.ext.compiler import compiles

    @compiles(BigInteger, "sqlite")
    def _bigint_sqlite(type_, compiler, **kw):  # SQLite only auto-increments INTEGER PRIMARY KEY
        return "INTEGER"

    with tempfile.TemporaryDirectory() as tmp:
        os.environ["OLH_DATABASE_URL"] = f"sqlite:///{tmp}/control.db"
        # Required settings of services that the cases never call.
        for name in ("JWT_SECRET", "POLARIS_ROOT_ID", "POLARIS_ROOT_SECRET", "S3_ROOT_USER", "S3_ROOT_PASSWORD"):
            os.environ.setdefault(f"OLH_{name}", "not-used-by-the-evaluation-0123456789")
        from openlakehouse import cli, db

        db.Base.metadata.create_all(db.get_engine())
        cli.main(["eval-agent", *args])


def report(files: list[str], json_out: str | None) -> int:
    from openlakehouse import evals

    merged = evals.merge([json.loads(Path(f).read_text()) for f in files])
    if json_out:
        Path(json_out).write_text(evals.dumps(merged))
    print(evals.format_markdown(merged))
    return 0 if merged["models"] else 1  # no model answered a single question


def main(argv: list[str]) -> int:
    if argv[:1] == ["run"]:
        run(argv[1:])
        return 0
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["run", "report"])
    ap.add_argument("files", nargs="+")
    ap.add_argument("--json", dest="json_out")
    args = ap.parse_args(argv)
    return report(args.files, args.json_out)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
