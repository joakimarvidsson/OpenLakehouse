"""The loans pipeline against the site itself. Not collected by default, because it needs the internet and a gigabyte:
``uv run pytest domains/loans/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week."""

from __future__ import annotations

import datetime as dt
import re

import duckdb
from openlakehouse_loans import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_loans import GOLD, Ctx


class Files(Ctx):
    """Reads the files of a table instead of loading it: two million loans are too many for the memory of a runner."""

    def sql(self, query):
        con = duckdb.connect()
        for name in set(re.findall(r"lakehouse\.(\w+\.\w+)", query)):
            tbl, view = self.catalog.load_table(name), name.replace(".", "__")
            files = [task.file.file_path.removeprefix("file://") for task in tbl.scan().plan_files()]
            if files:
                con.sql(f"CREATE VIEW {view} AS SELECT * FROM read_parquet({files!r})")
            else:
                con.register(view, tbl.schema().as_arrow().empty_table())
        return con.sql(re.sub(r"lakehouse\.(\w+)\.(\w+)", r"\1__\2", query)).to_arrow_table()


def test_all_loans_from_the_site(tmp_path):
    ctx = Files(SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"))
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    ((loans, as_of),) = ctx.rows(f"SELECT count(*), max(as_of) FROM {GOLD}.fct_loan")
    assert loans > 2_200_000 and dt.date.today() - as_of < dt.timedelta(days=200)
    # The SBA published 70,242 loans over 31.1 billion dollars for the program 7(a) in fiscal year 2024.
    ((n, billions),) = ctx.rows(
        f"SELECT loans, amount_usd / 1e9 FROM {GOLD}.fct_year WHERE program = '7a' AND fiscal_year = 2024"
    )
    assert abs(n - 70_242) < 700 and 30.8 < billions < 31.5
