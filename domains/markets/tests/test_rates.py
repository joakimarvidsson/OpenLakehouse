"""The markets pipeline on real rates of the European Central Bank, recorded in
``infra/compose/fixtures/ecb_rates.csv``, and the rules on rows that were changed by hand."""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

import duckdb
import httpx
import pyarrow as pa
import pytest
from openlakehouse.lakehouse.tables import conform
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_markets import pipeline as mod
from openlakehouse_markets import source
from openlakehouse_markets.currencies import CURRENCIES
from pyiceberg.catalog.sql import SqlCatalog
from pyiceberg.partitioning import UNPARTITIONED_PARTITION_SPEC
from pyiceberg.schema import Schema
from pyiceberg.types import DateType, DoubleType, LongType, NestedField, StringType, TimestamptzType

RECORDED = (Path(__file__).parents[3] / "infra/compose/fixtures/ecb_rates.csv").read_text()
PARAMS = {"days": 365, "start_date": "2024-01-01", "end_date": "2024-03-29", "symbols": 12}
# As the ECB delivers it: until 2001 it has a row without a rate for each holiday.
HOLIDAYS = """CURRENCY,CURRENCY_DENOM,TIME_PERIOD,OBS_VALUE,OBS_STATUS
JPY,EUR,2000-12-22,103.78,A
JPY,EUR,2000-12-25,,H
JPY,EUR,2000-12-26,,H
JPY,EUR,2000-12-27,106.08,A
USD,EUR,2000-12-22,0.924,A
USD,EUR,2000-12-25,,H
USD,EUR,2000-12-26,,H
USD,EUR,2000-12-27,0.931,A
"""


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    pipeline = "markets_medallion"

    def __init__(self, catalog, params):
        self.catalog, self.params, self.run_id = catalog, params, f"r{id(self)}"
        self.checks, self.edges = {}, []

    def sql(self, query):
        con = duckdb.connect()
        for name in set(re.findall(r"lakehouse\.(\w+\.\w+)", query)):
            con.register(name.replace(".", "__"), self.catalog.load_table(name).scan().to_arrow())
        return con.execute(re.sub(r"lakehouse\.(\w+)\.(\w+)", r"\1__\2", query)).to_arrow_table()

    def rows(self, query):
        return [tuple(r.values()) for r in self.sql(query).to_pylist()]

    def log(self, message, level="INFO"):
        pass

    def quality(self, table, check, passed, observed=None, expected=None, warn_only=False):
        self.checks[check] = bool(passed)
        return passed

    def lineage(self, sources, targets):
        self.edges.append((sources, targets))


def served(text, asked=None):
    """The service, answering with the recorded rows that a request is for."""

    def answer(request):
        if asked is not None:
            asked.append(request.url)
        q, codes = request.url.params, request.url.path.split(".")[1].split("+")
        head, *rows = text.splitlines(keepends=True)
        hit = [r for r in rows if r[:3] in codes and q["startPeriod"] <= r[8:18] <= q["endPeriod"]]
        return httpx.Response(200, text="".join([head, *hit]) if hit else "")

    return httpx.MockTransport(answer)


@pytest.fixture
def run(tmp_path, monkeypatch):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    real = source.fetch

    def go(text=RECORDED, **params):
        monkeypatch.setattr(source, "fetch", lambda *a: real(*a, transport=served(text), wait_s=0))
        ctx = Ctx(cat, {**PARAMS, **params})
        ctx.out = [s.fn(ctx) for s in mod.pipeline.steps]
        return ctx

    go.catalog = cat
    return go


def test_rates_become_features_with_their_symbol(run):
    ctx = run()
    # Known rates of the ECB: 2 January and 28 March 2024.
    assert ctx.rows(
        "SELECT trade_date, close FROM lakehouse.slv_markets.ohlcv_daily WHERE symbol = 'EURUSD' "
        "AND trade_date IN (DATE '2024-01-02', DATE '2024-03-28') ORDER BY 1"
    ) == [(dt.date(2024, 1, 2), 1.0956), (dt.date(2024, 3, 28), 1.0811)]
    assert ctx.rows("SELECT * EXCLUDE (first_date) FROM lakehouse.gld_markets.dim_symbol ORDER BY symbol LIMIT 2") == [
        ("EURAUD", "Australian dollar", "Oceania", "AUD", "EUR", dt.date(2024, 3, 28), 63),
        ("EURCAD", "Canadian dollar", "Americas", "CAD", "EUR", dt.date(2024, 3, 28), 63),
    ]
    joined = "lakehouse.gld_markets.fct_daily_features JOIN lakehouse.gld_markets.dim_symbol USING (symbol)"
    assert ctx.rows(f"SELECT count(*), count(DISTINCT region) FROM {joined}") == [(12 * 63, 4)]
    assert ctx.out[0].rows_out == ctx.out[1].rows_out == 12 * 63
    assert all(ctx.checks.values()), ctx.checks
    assert ctx.edges[0] == ([mod.SOURCE], [mod.BRONZE])


def test_the_same_days_again_change_nothing_and_more_symbols_are_added(run):
    q = "SELECT count(*), round(sum(close), 6) FROM lakehouse.slv_markets.ohlcv_daily"
    first = run().rows(q)
    again = run()
    assert again.rows(q) == first and again.out[1].rows_in == 12 * 63
    fewer = run(symbols=3, start_date="2024-03-01", end_date="2024-04-30")
    assert fewer.rows("SELECT count(DISTINCT symbol) FROM lakehouse.slv_markets.ohlcv_daily") == [(12,)]
    assert fewer.rows("SELECT count(*) FROM lakehouse.slv_markets.ohlcv_daily") == [(12 * 63 + 3 * 21,)]


def test_a_corrected_rate_replaces_the_first(run):
    run()
    fixed = run(RECORDED.replace("USD,EUR,2024-01-02,1.0956", "USD,EUR,2024-01-02,1.0999"))
    assert fixed.rows(
        "SELECT close FROM lakehouse.gld_markets.fct_daily_features WHERE symbol = 'EURUSD' "
        "AND trade_date = DATE '2024-01-02'"
    ) == [(1.0999,)]


def test_holidays_are_set_aside(run):
    ctx = run(HOLIDAYS, start_date="2000-12-20", end_date="2000-12-31", symbols=2)
    assert ctx.out[1].rows_out == 4 and all(ctx.checks.values())
    assert ctx.rows("SELECT _reject_reason, count(*) FROM lakehouse.slv_markets.ohlcv_rejects GROUP BY 1") == [
        ("no rate: holiday", 4)
    ]


@pytest.mark.parametrize(
    "value, reason",
    [("", "no rate"), ("n/a", "not a number"), ("NaN", "not a number"), ("0", "non-positive rate")],
)
def test_bad_values_are_set_aside(run, value, reason):
    ctx = run(RECORDED.replace("USD,EUR,2024-01-02,1.0956", f"USD,EUR,2024-01-02,{value}"))
    assert ctx.rows("SELECT symbol, date, _reject_reason FROM lakehouse.slv_markets.ohlcv_rejects") == [
        ("EURUSD", "2024-01-02", reason)
    ]
    assert ctx.out[1].rows_out == 12 * 63 - 1


def test_a_run_that_fails_leaves_gold_alone(run):
    gold = "SELECT count(*), round(sum(close), 6) FROM lakehouse.gld_markets.fct_daily_features"
    before = run().rows(gold)
    with pytest.raises(DataQualityError, match="broke a rule"):
        run(re.sub(r"^(USD.*),[\d.]+,A$", r"\1,?,A", RECORDED, flags=re.M))
    with pytest.raises(DataQualityError, match="no rates from 2024-01-06"):
        run(start_date="2024-01-06", end_date="2024-01-07")  # a weekend
    with pytest.raises(ValueError, match="end must be >= start"):
        run(start_date="2024-02-01", end_date="2024-01-01")
    assert Ctx(run.catalog, {}).rows(gold) == before


def _table(cat, ident, columns, required, rows):
    """A table as versions before 1.18 made it."""
    kinds = {"trade_date": DateType(), "volume": LongType(), "_ingested_at": TimestamptzType()}
    text = ("symbol", "date", "currency", "_source", "_batch_id")
    schema = Schema(
        *[
            NestedField(i, c, StringType() if c in text else kinds.get(c, DoubleType()), required=c in required)
            for i, c in enumerate(columns, 1)
        ]
    )
    cat.create_namespace_if_not_exists(ident.split(".")[0])
    table = cat.create_table(ident, schema, partition_spec=UNPARTITIONED_PARTITION_SPEC)
    table.append(conform(pa.Table.from_pylist(rows), table))


def test_generated_rows_of_earlier_versions_go_away(run):
    now, day = dt.datetime(2026, 1, 1, tzinfo=dt.UTC), dt.date(2024, 1, 2)
    prices = {"open": 1.0, "high": 2.0, "low": 1.0, "close": 1.5, "volume": 5, "currency": "USD", "_ingested_at": now}
    made_up = {**prices, "symbol": "SYNADG00", "date": "2024-01-02", "trade_date": day, "_source": mod.GENERATED}
    own = {**made_up, "symbol": "SYNA", "_source": "file://mine"}  # a real ticker that someone loaded
    bars = ["open", "high", "low", "close", "volume", "currency", "_ingested_at"]
    silver = ["symbol", "trade_date", *bars]
    _table(run.catalog, mod.BRONZE, ["symbol", "date", *bars, "_source"], [], [made_up, own])
    _table(run.catalog, mod.SILVER, silver, silver[:-1], [made_up, own])
    before = run.catalog.load_table(mod.SILVER).current_snapshot().snapshot_id

    ctx = Ctx(run.catalog, PARAMS)
    assert mod.remove_generated(ctx) == 2 and mod.remove_generated(ctx) == 0
    for ident in (mod.BRONZE, mod.SILVER):
        assert ctx.rows(f"SELECT symbol FROM lakehouse.{ident}") == [("SYNA",)]
    # The earlier version of the table is still there, for going back.
    assert run.catalog.load_table(mod.SILVER).scan(snapshot_id=before).to_arrow().num_rows == 2


def test_an_existing_installation_moves_to_real_rates(run):
    now, day = dt.datetime(2026, 1, 1, tzinfo=dt.UTC), dt.date(2024, 1, 2)
    row = {
        **{"symbol": "SYNADG00", "date": "2024-01-02", "trade_date": day, "currency": "USD", "_ingested_at": now},
        **{"open": 1.0, "high": 2.0, "low": 1.0, "close": 1.5, "volume": 5, "_source": mod.GENERATED},
    }
    bars = ["open", "high", "low", "close", "volume", "currency", "_ingested_at"]
    silver = ["symbol", "trade_date", *bars]
    _table(run.catalog, mod.BRONZE, ["symbol", "date", *bars, "_source"], [], [row])
    _table(run.catalog, mod.SILVER, silver, silver[:-1], [row])
    ctx = run()
    assert ctx.rows(
        "SELECT count(*), count(volume), count(close), bool_and(symbol LIKE 'EUR%') "
        "FROM lakehouse.slv_markets.ohlcv_daily"
    ) == [(12 * 63, 0, 12 * 63, True)]
    assert ctx.rows("SELECT count(DISTINCT symbol) FROM lakehouse.gld_markets.dim_symbol") == [(12,)]


def test_requests_and_answers():
    asked = []
    parts = list(
        source.fetch("http://x/", ["USD", "JPY"], dt.date(2023, 12, 1), dt.date(2024, 1, 5), served(RECORDED, asked))
    )
    assert [len(p) for p in parts] == [0, 8]
    assert asked[1].path == "/D.USD+JPY.EUR.SP00.A"
    assert dict(asked[1].params) == {"startPeriod": "2024-01-01", "endPeriod": "2024-01-05", "format": "csvdata"}
    with pytest.raises(source.SourceError, match="without the columns CURRENCY"):
        source.parse("<html>maintenance</html>")


def test_parameters():
    p = mod.pipeline.resolve_params({"symbols": "3", "seed": 7, "inject_errors": True})  # a schedule from before 1.18
    assert p == {"days": 365, "start_date": None, "end_date": None, "symbols": 3}
    assert mod.wanted(p) == ["USD", "JPY", "GBP"] and mod.wanted({"symbols": 500}) == list(CURRENCIES)
    assert mod.period(p, dt.date(2026, 12, 24)) == (dt.date(2025, 12, 25), dt.date(2026, 12, 24))
    with pytest.raises(ValueError, match="Unknown"):
        mod.pipeline.resolve_params({"bogus": 1})
