"""The crypto pipeline against Hyperliquid itself. Not collected by default, because it needs the internet:
``uv run pytest domains/crypto/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week, so that a change
of the format is noticed. What it loads is not kept."""

from __future__ import annotations

from openlakehouse_crypto import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_crypto import Ctx


def test_the_last_weeks_from_the_exchange(tmp_path):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    ctx = Ctx(cat, mod.pipeline.resolve_params({"coins": "BTC,ETH", "days": 25}))
    for step in mod.pipeline.steps:
        step.fn(ctx)
    found = ctx.rows(
        "SELECT coin, count(*), count(volatility_30d), min(funding_hours) >= 23, max(is_listed) "
        "FROM lakehouse.gld_crypto.fct_coin_day JOIN lakehouse.gld_crypto.dim_coin USING (coin) GROUP BY 1 ORDER BY 1"
    )
    assert found == [("BTC", 25, 5, True, True), ("ETH", 25, 5, True, True)] and all(ctx.checks.values())
    assert ctx.rows(
        "SELECT count(*) > 100, min(open_interest_usd) >= 0 FROM lakehouse.gld_crypto.fct_coin_snapshot"
    ) == [(True, True)]
    assert ctx.rows(
        "SELECT venue, max(abs(funding_rate_yearly)) < 5 FROM lakehouse.gld_crypto.fct_venue_funding "
        "WHERE coin = 'BTC' GROUP BY 1 ORDER BY 1"
    ) == [("Binance", True), ("Bybit", True), ("Hyperliquid", True)]
