"""The crypto pipeline on answers that were written by hand in the exchange's format. The exchange publishes no licence
to copy its data, so none is recorded here. ``live.py`` asks the exchange itself."""

from __future__ import annotations

import copy
import datetime as dt
import json
import re
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.config import get_settings
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_crypto import pipeline as mod
from openlakehouse_crypto.source import DAY_MS, Exchange, Pace, SourceError, day_ms
from pyiceberg.catalog.sql import SqlCatalog

EXAMPLE = json.loads((Path(__file__).parents[3] / "infra/compose/fixtures/hyperliquid_example.json").read_text())
PARAMS = {"coins": "", "top": 2, "days": 3, "end_date": "2026-01-03"}
D1, D2, D3 = (dt.date(2026, 1, d) for d in (1, 2, 3))


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    pipeline = "crypto_medallion"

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


def served(data, asked, page=500):
    def answer(request):
        ask = json.loads(request.content)
        asked.append((request, ask))
        req = ask.get("req", ask)
        if ask["type"] == "metaAndAssetCtxs":
            return httpx.Response(200, json=[{"universe": data["universe"]}, data["now"]])
        rows, name, time = (
            (data["candles"], "s", "t") if ask["type"] == "candleSnapshot" else (data["funding"], "coin", "time")
        )
        hit = [r for r in rows if r[name] == req["coin"] and req["startTime"] <= r[time] <= req["endTime"]]
        return httpx.Response(200, json=hit[:page])

    return httpx.MockTransport(answer)


@pytest.fixture
def run(tmp_path, monkeypatch):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")

    def go(data=EXAMPLE, **params):
        asked = []
        monkeypatch.setattr(mod, "Exchange", lambda url: Exchange(url, served(data, asked), 0))
        ctx = Ctx(cat, {**PARAMS, **params})
        ctx.out, ctx.asked = [s.fn(ctx) for s in mod.pipeline.steps], asked
        return ctx

    go.catalog = cat
    return go


@pytest.fixture
def data():
    return copy.deepcopy(EXAMPLE)


def test_days_and_hours_become_facts_with_their_coin(run):
    ctx = run()
    assert ctx.rows(
        "SELECT trade_date, close, volume_usd, trades, round(return_1d, 4), volatility_30d, round(funding_rate, 6), "
        "funding_hours, round(funding_rate_yearly, 4) FROM lakehouse.gld_crypto.fct_coin_day WHERE coin = 'BTC'"
    ) == [
        (D1, 100.0, 200.0, 7, None, None, 0.0004, 2, 1.752),
        (D2, 120.0, 360.0, 9, 0.2, None, -0.0002, 1, -1.752),
        (D3, 90.0, 360.0, 5, -0.25, None, None, None, None),
    ]
    assert ctx.rows(
        "SELECT coin, units, is_listed, max_leverage, first_date, last_date, trading_days "
        "FROM lakehouse.gld_crypto.dim_coin"
    ) == [
        ("BTC", 1, True, 40, D1, D3, 3),
        ("ETH", 1, True, 25, None, None, 0),  # known, but not among the most traded
        ("MATIC", 1, False, 20, None, None, 0),
        ("kPEPE", 1000, True, 10, D2, D3, 2),
    ]
    # The exchange fills days before a coin was traded with prices from elsewhere.
    assert ctx.rows("SELECT table_name, coin, time_ms, reason FROM lakehouse.slv_crypto.rejects") == [
        (mod.CANDLES, "kPEPE", str(day_ms(D1)), "no trades")
    ]
    joined = "lakehouse.gld_crypto.fct_coin_day JOIN lakehouse.gld_crypto.dim_coin USING (coin)"
    assert ctx.rows(f"SELECT count(*) FROM {joined}") == [(5,)]
    assert all(ctx.checks.values()), ctx.checks


def test_only_the_address_for_information_is_called_and_without_a_key(run, monkeypatch):
    monkeypatch.setattr(get_settings(), "hyperliquid_url", "http://x/info")
    asked = run().asked
    assert {(r.method, r.url.path) for r, _ in asked} == {("POST", "/info")}
    assert {a["type"] for _, a in asked} == {"metaAndAssetCtxs", "candleSnapshot", "fundingHistory"}
    assert not any("authorization" in r.headers or "user" in a for r, a in asked)


def test_loading_again_changes_nothing_and_other_coins_stay(run):
    q = "SELECT * FROM lakehouse.gld_crypto.fct_coin_day ORDER BY coin, trade_date"
    first = run().rows(q)
    assert run().rows(q) == first
    more = run(coins="ETH", days=2, end_date="2026-01-02")
    assert more.rows("SELECT coin, count(*) FROM lakehouse.gld_crypto.fct_coin_day GROUP BY 1 ORDER BY 1") == [
        ("BTC", 3),
        ("ETH", 1),
        ("kPEPE", 2),
    ]


def test_known_funding_rates_are_not_asked_for_again(run, data):
    first = day_ms(D1)
    data["funding"] = [
        {"coin": "BTC", "fundingRate": "0.0001", "premium": "0", "time": first + h * mod.HOUR_MS + 7} for h in range(72)
    ]
    run(data, coins="BTC", end_date="2026-01-02", days=2)
    later = [a["startTime"] for _, a in run(data, coins="BTC").asked if a["type"] == "fundingHistory"]
    assert later == [first + 48 * mod.HOUR_MS]
    ctx = run(data, coins="BTC", days=4)  # an earlier day: known hours do not reach back to it, so all are loaded
    assert [a["startTime"] for _, a in ctx.asked if a["type"] == "fundingHistory"] == [first - DAY_MS]
    assert ctx.rows("SELECT count(*), count(DISTINCT hour) FROM lakehouse.slv_crypto.funding_hourly") == [(72, 72)]


def test_funding_rates_come_in_pages(monkeypatch, data):
    monkeypatch.setattr("openlakehouse_crypto.source.PAGE", 1)
    asked = []
    with Exchange("http://x", served(data, asked, page=1), 0) as exchange:
        rows = list(exchange.funding("BTC", day_ms(D1), day_ms(D3)))
    assert [r["funding_rate"] for r in rows] == ["0.0001", "0.0003", "-0.0002"] and len(asked) == 4


@pytest.mark.parametrize(
    "change, reason",
    [
        ({"c": "?"}, "not a number"),
        ({"l": "0.0"}, "non-positive price"),
        ({"h": "50.0"}, "high or low does not fit"),
        ({"v": None}, "missing volume"),
    ],
)
def test_bad_days_are_set_aside(run, data, change, reason):
    many = [{**data["candles"][0], "t": day_ms(D3) - n * DAY_MS} for n in range(30)]
    many[4].update(change)
    ctx = run({**data, "candles": many}, coins="BTC", days=30)
    assert ctx.rows("SELECT time_ms, reason FROM lakehouse.slv_crypto.rejects") == [(str(many[4]["t"]), reason)]
    # The day after the gap has no return, because the day before it is missing.
    assert ctx.rows("SELECT count(*), count(return_1d) FROM lakehouse.gld_crypto.fct_coin_day") == [(29, 27)]
    assert ctx.rows("SELECT max(volatility_30d) FROM lakehouse.gld_crypto.fct_coin_day") == [(0.0,)]


def test_a_run_that_fails_leaves_gold_alone(run, data):
    gold = "SELECT count(*), sum(close) FROM lakehouse.gld_crypto.fct_coin_day"
    before = run().rows(gold)
    data["candles"][0]["c"] = "?"
    with pytest.raises(DataQualityError, match="broke a rule"):
        run(data)
    with pytest.raises(DataQualityError, match="no prices from 2025"):
        run(end_date="2025-06-01")
    with pytest.raises(ValueError, match="no coin NOPE"):
        run(coins="BTC, NOPE")
    assert Ctx(run.catalog, {}).rows(gold) == before


def test_the_pace_stays_below_the_limit(monkeypatch):
    clock, slept = [0.0], []
    monkeypatch.setattr("openlakehouse_crypto.source.time.monotonic", lambda: clock[0])

    def sleep(seconds):
        slept.append(seconds)
        clock[0] += seconds

    pace = Pace(points=100, sleep=sleep)
    for _ in range(5):
        pace.before(45)
        clock[0] += 1
    assert slept == [58.0, 58.0]


def test_an_unknown_format_is_an_error():
    for body in ("<html>maintenance</html>", "{}", '[{"universe": [{}]}, [{}]]', "[]", '[{"universe": [{}]}, []]'):
        page = httpx.MockTransport(lambda r, body=body: httpx.Response(200, text=body))
        with Exchange("http://x", page, 0) as exchange, pytest.raises(SourceError, match="does not know"):
            exchange.coins()


def test_parameters():
    p = mod.pipeline.resolve_params({})
    assert p == {"coins": "", "top": 10, "days": 90, "end_date": None}
    assert mod.period(p, dt.date(2026, 12, 26)) == (dt.date(2026, 9, 27), dt.date(2026, 12, 25))
    assert mod.named({"coins": " BTC, ETH,"}) == ["BTC", "ETH"]
    for bad in ({"top": 0}, {"days": 0}, {"days": 5000}, {"end_date": "2999-01-01"}, {"coins": "A," * 101}):
        with pytest.raises(ValueError, match="must be|at most"):
            mod.pipeline.resolve_params(bad)
