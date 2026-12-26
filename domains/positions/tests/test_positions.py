"""The positions pipeline on the CFTC's real reports of four markets, recorded in ``cftc_positions.csv`` (work of the US
government, free of copyright in the United States). ``live.py`` asks the CFTC itself."""

from __future__ import annotations

import csv
import datetime as dt
import io
import re
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_positions import pipeline as mod
from openlakehouse_positions import source
from pyiceberg.catalog.sql import SqlCatalog

TEXT = (Path(__file__).parents[3] / "infra/compose/fixtures/cftc_positions.csv").read_text()
HEAD, *ROWS = csv.reader(io.StringIO(TEXT))
PARAMS = {"weeks": 104, "end_date": "2026-12-21"}
NEWEST = dt.date(2026, 12, 21)


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    pipeline = "positions_medallion"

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


def served(rows, asked):
    def answer(request):
        q = request.url.params
        asked.append(q)
        start, end = re.search(r"between '(.{10})' and '(.{10})'", q["$where"]).groups()
        hit = [r for r in rows if start <= r[1][:10] <= end]
        out = io.StringIO()
        csv.writer(out).writerows([HEAD, *hit[int(q["$offset"]) :][: int(q["$limit"])]])
        return httpx.Response(200, text=out.getvalue())

    return httpx.MockTransport(answer)


@pytest.fixture
def run(tmp_path, monkeypatch):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    fetch = source.fetch

    def go(rows=ROWS, **params):
        asked = []
        monkeypatch.setattr(source, "fetch", lambda url, a, b: fetch(url, a, b, served(rows, asked), 0))
        ctx = Ctx(cat, {**PARAMS, **params})
        ctx.out, ctx.asked = [s.fn(ctx) for s in mod.pipeline.steps], asked
        return ctx

    go.catalog = cat
    return go


@pytest.fixture
def rows():
    return [list(r) for r in ROWS]


def of(rows, code, day):
    return next(r for r in rows if r[0] == code and r[1].startswith(day))


def put(row, **values):
    for ours, value in values.items():
        row[HEAD.index(source.COLUMNS[ours])] = value


def test_reports_become_facts_with_their_market(run):
    ctx = run()
    assert ctx.rows(
        "SELECT market_code, market_name, exchange, commodity_subgroup, is_consolidated, reports, last_report, "
        "in_newest_report FROM lakehouse.gld_positions.dim_market"
    ) == [
        ("002602", "CORN", "CHICAGO BOARD OF TRADE", "GRAINS", False, 104, NEWEST, True),
        ("067651", "WTI-PHYSICAL", "NEW YORK MERCANTILE EXCHANGE", "PETROLEUM AND PRODUCTS", False, 104, NEWEST, True),
        ("088691", "GOLD", "COMMODITY EXCHANGE INC.", "PRECIOUS METALS", False, 104, NEWEST, True),
        ("13874+", "S&P 500 Consolidated", "CHICAGO MERCANTILE EXCHANGE", "STOCK INDICES", True, 104, NEWEST, True),
    ]
    joined = "lakehouse.gld_positions.fct_market_report JOIN lakehouse.gld_positions.dim_market USING (market_code)"
    assert ctx.rows(f"SELECT count(*) FROM {joined}") == [(len(ROWS),)]
    # Corn on the newest day, against the CFTC's own numbers.
    (corn,) = ctx.rows(
        "SELECT open_interest, noncommercial_net, commercial_net, small_net, round(noncommercial_net_share, 3), "
        "noncommercial_net_change FROM lakehouse.gld_positions.fct_market_report "
        f"WHERE market_code = '002602' AND report_date = DATE '{NEWEST}'"
    )
    raw = [int(x) for x in of(ROWS, "002602", "2026-12-21")[7:15]]
    before = [int(x) for x in of(ROWS, "002602", "2026-12-16")[7:15]]
    net = raw[1] - raw[2]
    assert corn == (raw[0], net, raw[4] - raw[5], raw[6] - raw[7], round(net / raw[0], 3), net - before[1] + before[2])
    assert sum(corn[1:4]) == 0  # for every contract bought, one is sold
    assert all(ctx.checks.values()) and len(ctx.asked) == 3  # one question for each calendar year


def test_the_place_in_three_years_needs_fifty_reports(run):
    ctx = run()
    assert ctx.rows(
        "SELECT count(range_3y), min(range_3y) >= 0, max(range_3y) FROM lakehouse.gld_positions.fct_market_report "
        "WHERE market_code = '088691'"
    ) == [(104 - 49, True, 1.0)]


def test_a_gap_has_no_change(run, rows):
    late = [r for r in rows if not "2026-11-01" < r[1] < "2026-12-01"]
    q = (
        "SELECT report_date, open_interest_change IS NULL FROM lakehouse.gld_positions.fct_market_report "
        "WHERE market_code = '088691' AND report_date > DATE '2026-10-25' ORDER BY 1"
    )
    found = run(late).rows(q)
    assert found[:3] == [(dt.date(2026, 10, 27), False), (dt.date(2026, 12, 1), True), (dt.date(2026, 12, 8), False)]
    assert not any(missing for _, missing in run().rows(q))  # the missing reports arrive


def test_loading_again_changes_nothing_and_corrections_count(run, rows):
    q = "SELECT * FROM lakehouse.gld_positions.fct_market_report ORDER BY market_code, report_date"
    first = run().rows(q)
    assert run(weeks=4).rows(q) == first
    gold = of(rows, "088691", "2026-12-21")
    put(gold, traders="1", market_and_exchange="GOLD (NEW NAME) - ANOTHER EXCHANGE,", group_name="")
    ctx = run(rows, weeks=2)
    assert ctx.rows(
        "SELECT market_name, exchange, commodity_group, traders FROM lakehouse.gld_positions.dim_market "
        "JOIN lakehouse.gld_positions.fct_market_report USING (market_code) "
        f"WHERE market_code = '088691' AND report_date = DATE '{NEWEST}'"
    ) == [("GOLD (NEW NAME)", "ANOTHER EXCHANGE", "NATURAL RESOURCES", 1)]
    assert len(ctx.rows(q)) == len(first)


@pytest.mark.parametrize(
    "change, reason",
    [
        ({"open_interest": "1"}, "the parts do not add up"),
        ({"small_long": "?"}, "missing number"),
        ({"small_long": "-5"}, "negative number"),
        ({"report_date": "soon"}, "missing market or day"),
        ({"market_and_exchange": ""}, "missing name"),
    ],
)
def test_bad_rows_are_set_aside(rows, change, reason):
    bad = rows[5]
    put(bad, **change)
    found = sorted_rows(rows)
    assert [r["reason"] for r in found if r["reason"]] == [reason] and len(found) == len(rows)


def sorted_rows(rows):
    con = duckdb.connect()
    text = io.StringIO()
    csv.writer(text).writerows([HEAD, *rows])
    batch = mod.pa.Table.from_pylist(
        [{**r, "_batch_id": "r", "_ingested_at": dt.datetime(2026, 1, 1)} for r in source.parse(text.getvalue())]
    )
    con.register("batch", batch)
    return con.sql(mod.SILVER_SQL).to_arrow_table().to_pylist()


def test_a_run_that_fails_leaves_gold_alone(run, rows):
    gold = "SELECT count(*), sum(open_interest) FROM lakehouse.gld_positions.fct_market_report"
    before = run().rows(gold)
    for r in rows[::10]:
        put(r, open_interest="1")
    with pytest.raises(DataQualityError, match="broke a rule"):
        run(rows)
    with pytest.raises(DataQualityError, match="no reports from"):
        run(end_date="1970-01-01")
    assert Ctx(run.catalog, {}).rows(gold) == before


def test_a_long_year_comes_in_pages(monkeypatch):
    monkeypatch.setattr(source, "PAGE", 100)
    asked = []
    day = dt.date(2025, 1, 1)
    pages = list(source.fetch("http://x", day, dt.date(2025, 12, 31), served(ROWS, asked), 0))
    n = sum(r[1].startswith("2025") for r in ROWS)
    assert [len(p) for p in pages] == [100, 100, n - 200] and [q["$offset"] for q in asked] == ["0", "100", "200"]


def test_an_unknown_format_is_an_error():
    with pytest.raises(source.SourceError, match="without the columns"):
        source.parse("<html>maintenance</html>")


def test_parameters():
    p = mod.pipeline.resolve_params({})
    assert p == {"weeks": 156, "end_date": None}
    assert mod.period({"weeks": 1}, dt.date(2026, 12, 26)) == (dt.date(2026, 12, 20), dt.date(2026, 12, 26))
    for bad in ({"weeks": 0}, {"weeks": 5000}, {"end_date": "soon"}):
        with pytest.raises(ValueError, match="must be|Invalid|invalid"):
            mod.pipeline.resolve_params(bad)
