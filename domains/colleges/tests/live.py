"""The colleges pipeline against the site itself. Not collected by default, because it needs the internet:
``uv run pytest domains/colleges/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week."""

from __future__ import annotations

import datetime as dt

from openlakehouse_colleges import pipeline as mod
from openlakehouse_colleges import source
from pyiceberg.catalog.sql import SqlCatalog
from test_colleges import GOLD, Ctx


def test_the_newest_years_of_all_colleges(tmp_path):
    first = dt.date.today().year - 4
    ctx = Ctx(SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"), first_year=first)
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    ((colleges, students, fee, share),) = ctx.rows(
        "SELECT sum(colleges), sum(students), max(tuition_in_state_usd) FILTER (owner = 'public' AND main_degree = "
        "'bachelor'), max(completion_pct) FILTER (owner = 'public' AND main_degree = 'bachelor') "
        f"FROM {GOLD}.fct_usa_year WHERE year = {first}"
    )
    assert colleges > 4_000 and 11e6 < students < 20e6 and 9_000 < fee < 20_000 and 50 < share < 80
    ((places, earners),) = ctx.rows(
        f"SELECT count(d.latitude), count(f.earnings_10y_usd) FROM {GOLD}.fct_college f "
        f"JOIN {GOLD}.dim_college d USING (college_id)"
    )
    assert places > 4_500 and earners > 4_000
    ((programs, known),) = ctx.rows(
        f"SELECT count(*), count(earnings_4y_usd) FROM {GOLD}.fct_usa_program WHERE degree = 'bachelor'"
    )
    assert programs > 300 and known > 200


def test_the_first_year_has_the_columns_of_today():
    with source.client() as http, source.edition(http, mod.SOURCE) as edition:
        assert min(edition.years) == source.FIRST_YEAR
        rows = source.read(edition.archive, edition.years[source.FIRST_YEAR], source.COLLEGE)
    assert rows.num_rows > 6_000
