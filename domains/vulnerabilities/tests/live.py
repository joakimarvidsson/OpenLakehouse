"""The security flaws pipeline against the sources themselves, with the flaws of two years. Not collected by default,
because it needs the internet: ``uv run pytest domains/vulnerabilities/tests/live.py``.
``.github/workflows/live-data.yml`` runs it every week."""

from __future__ import annotations

import datetime as dt

from openlakehouse_vulnerabilities import pipeline as mod
from test_vulnerabilities import GOLD, Ctx, catalog


def test_flaws_and_attacks_of_today(tmp_path):
    year = dt.date.today().year - 1
    ctx = Ctx(catalog(tmp_path), first_file=year)
    for step in mod.pipeline.steps:
        print(step.fn(ctx).message)
    assert ctx.checks
    ((flaws, named, exploited, likely),) = ctx.rows(
        "SELECT count(*), count(maker), count(*) FILTER (is_exploited), count(attack_probability) "
        f"FROM {GOLD}.dim_flaw WHERE year(published_on) = {year}"
    )
    assert flaws > 30_000 and named > 0.9 * flaws and exploited > 100 and likely > 0.95 * flaws
