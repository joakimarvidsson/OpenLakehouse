"""The elections pipeline against the site itself. Not collected by default, because it needs the internet:
``uv run pytest domains/elections/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week."""

from __future__ import annotations

import datetime as dt

from openlakehouse_elections import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_elections import GOLD, Ctx


def test_the_last_cycles_from_the_site(tmp_path):
    ctx = Ctx(SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"), first_cycle=2022)
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    ((newest,),) = ctx.rows(f"SELECT max(cycle) FROM {GOLD}.fct_candidate_cycle")
    assert newest >= dt.date.today().year - 1
    ((raised, outside),) = ctx.rows(
        "SELECT sum(receipts_usd) / 1e9, sum(outside_for_usd + outside_against_usd) / 1e9 "
        f"FROM {GOLD}.fct_party_cycle WHERE cycle = 2024"
    )
    assert 5.5 < raised < 6.1 and 4.2 < outside < 4.6
    ((race, dollars),) = ctx.rows(
        f"SELECT race, total_usd / 1e6 FROM {GOLD}.fct_race_cycle WHERE cycle = 2024 AND office = 'Senate' "
        "ORDER BY total_usd DESC LIMIT 1"
    )
    assert race == "Senate OH" and 430 < dollars < 470
