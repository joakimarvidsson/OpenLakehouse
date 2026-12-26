"""The Europe pipeline on Eurostat's own answers for January 2023 to November 2026, without the countries that may not
be passed on (values unchanged). ``live.py`` asks Eurostat itself."""

from __future__ import annotations

import datetime as dt
import json
import re
import zipfile
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_europe import pipeline as mod
from openlakehouse_europe import source
from openlakehouse_europe.indicators import INDICATORS, INDUSTRY, JOBS, PRICES, TABLES, YIELDS
from openlakehouse_europe.places import PLACES
from pyiceberg.catalog.sql import SqlCatalog

with zipfile.ZipFile(Path(__file__).parents[3] / "infra/compose/fixtures/eurostat_europe.zip") as z:
    ANSWERS = {t: json.loads(z.read(f"{t}.json")) for t in TABLES}
FACTS = "SELECT * FROM lakehouse.gld_europe.fct_indicator_month ORDER BY ALL"
WIDE = "lakehouse.gld_europe.fct_country_month"


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    pipeline = "europe_medallion"

    def __init__(self, catalog, params):
        self.catalog, self.params, self.run_id = catalog, params, f"r{id(self)}"
        self.checks, self.edges, self.logs = {}, [], []

    def sql(self, query):
        con = duckdb.connect()
        for name in set(re.findall(r"lakehouse\.(\w+\.\w+)", query)):
            con.register(name.replace(".", "__"), self.catalog.load_table(name).scan().to_arrow())
        return con.execute(re.sub(r"lakehouse\.(\w+)\.(\w+)", r"\1__\2", query)).to_arrow_table()

    def rows(self, query):
        return [tuple(r.values()) for r in self.sql(query).to_pylist()]

    def log(self, message, level="INFO"):
        self.logs.append(message)

    def quality(self, table, check, passed, observed=None, expected=None, warn_only=False):
        self.checks[check] = bool(passed)
        return passed

    def lineage(self, sources, targets):
        self.edges.append((sources, targets))


@pytest.fixture
def run(tmp_path):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")

    def go(answers=ANSWERS):
        asked = {}

        def answer(r: httpx.Request) -> httpx.Response:
            table = r.url.path.rsplit("/", 1)[1]
            asked[table] = r.url.params
            return httpx.Response(200, json=answers[table])

        ctx = Ctx(cat, {})
        first, *others = mod.pipeline.steps
        ctx.out = [first.fn(ctx, httpx.MockTransport(answer), 0), *(s.fn(ctx) for s in others)]
        ctx.asked = asked
        return ctx

    go.catalog = cat
    return go


def cell(answer, **where) -> str:
    """The number of one value in Eurostat's long list."""
    at = 0
    for name, size in zip(answer["id"], answer["size"], strict=True):
        index = answer["dimension"][name]["category"]["index"]
        at = at * size + (index[where[name]] if name in where else 0)
    return str(at)


def edited(table, change, updated="2027-01-20T11:00:00+0100"):
    """A newer edition, in which ``change(answer)`` was done to one table."""
    answers = json.loads(json.dumps(ANSWERS))
    answers[table]["updated"] = updated
    change(answers[table])
    return answers


def with_value(table, value, **where):
    return edited(table, lambda a: a["value"].update({cell(a, **where): value}))


SWEDEN = {"unit": "RCH_A", "coicop18": "TOTAL", "geo": "SE", "time": "2026-10"}


def test_figures_are_what_eurostat_says(run):
    ctx = run()
    # Euro indicators of November and December 2026, from Eurostat's own tables.
    assert ctx.rows(
        "SELECT inflation_pct, core_inflation_pct, energy_inflation_pct, unemployment_pct, youth_unemployment_pct, "
        f"industrial_production_index FROM {WIDE} WHERE country_code = 'EMU' AND month = '2026-10-01'"
    ) == [(4.0, 2.6, 21.0, 6.6, 15.7, 97.9)]
    assert ctx.rows(
        f"SELECT bond_yield_pct, inflation_pct, real_bond_yield_pct FROM {WIDE} "
        "WHERE country_code = 'SWE' AND month = '2026-10-01'"
    ) == [(3.17, 0.6, 2.57)]
    assert all(ctx.checks.values()), ctx.checks
    assert ctx.rows("SELECT count(*) FROM lakehouse.slv_europe.rejects") == [(0,)]


def test_every_value_of_the_answer_is_found_where_it_belongs(run):
    """The answer is one long list. A mistake in counting would give a country the values of its neighbour."""
    ctx = run()
    for table, line, indicator in (
        (PRICES, {"unit": "RCH_A", "coicop18": "NRG"}, "energy_inflation_pct"),
        (JOBS, {"unit": "THS_PER", "age": "TOTAL"}, "unemployed_thousand"),
        (YIELDS, {}, "bond_yield_pct"),
        (INDUSTRY, {}, "industrial_production_index"),
    ):
        a = ANSWERS[table]
        for geo, code in (("EL", "GRC"), ("AT", "AUT"), ("SK", "SVK")):
            want = [
                a["value"].get(cell(a, **line, geo=geo, time=t))
                for t in sorted(a["dimension"]["time"]["category"]["index"])
            ]
            got = ctx.rows(
                "SELECT value FROM lakehouse.gld_europe.fct_indicator_month "
                f"WHERE indicator = '{indicator}' AND country_code = '{code}' ORDER BY month"
            )
            assert [g for (g,) in got] == [w for w in want if w is not None], (indicator, code)


def test_the_location_dimension_joins_to_every_fact(run):
    ctx = run()
    assert ctx.rows(
        "SELECT * FROM lakehouse.gld_europe.dim_country WHERE country_code IN ('GRC', 'SWE', 'EMU') ORDER BY 1"
    ) == [
        ("EMU", "Euro area", None, "EA", True, "Group", None, False),
        ("GRC", "Greece", "GR", "EL", False, "EU member", 2001, True),
        ("SWE", "Sweden", "SE", "SE", False, "EU member", None, False),
    ]
    facts, joined = ctx.rows(
        "SELECT count(*) FROM lakehouse.gld_europe.fct_indicator_month UNION ALL SELECT count(*) FROM "
        "lakehouse.gld_europe.fct_indicator_month JOIN lakehouse.gld_europe.dim_country USING (country_code) "
        "JOIN lakehouse.gld_europe.dim_indicator USING (indicator)"
    )
    assert facts == joined and facts[0] > 15_000


def test_changes_and_the_rank_in_the_union(run):
    ctx = run()
    ((value, month, year),) = ctx.rows(
        "SELECT f.value, f.value - m.value - f.change_1m, f.value - y.value - f.change_1y "
        "FROM lakehouse.gld_europe.fct_indicator_month f JOIN lakehouse.gld_europe.fct_indicator_month m "
        "USING (indicator, country_code) "
        "JOIN lakehouse.gld_europe.fct_indicator_month y USING (indicator, country_code) "
        "WHERE indicator = 'unemployment_pct' AND country_code = 'SWE' AND f.month = '2026-10-01' "
        "AND m.month = '2026-09-01' AND y.month = '2025-10-01'"
    )
    assert value == 8.2 and abs(month) < 1e-6 and abs(year) < 1e-6
    ranks = ctx.rows(
        "SELECT status, count(*), count(rank_in_eu), min(rank_in_eu) FROM lakehouse.gld_europe.fct_indicator_month "
        "JOIN lakehouse.gld_europe.dim_country USING (country_code) "
        "WHERE indicator = 'inflation_pct' AND month = '2026-10-01' GROUP BY 1 ORDER BY 1"
    )
    assert [r[0] for r in ranks] == ["EFTA member", "EU candidate", "EU member", "Group"]
    assert ranks[2][1:] == (27, 27, 1) and all(r[2] == 0 for i, r in enumerate(ranks) if i != 2)


def test_only_countries_whose_data_is_free_are_kept(run):
    def rename(a):
        for part in ("index", "label"):
            c = a["dimension"]["geo"]["category"][part]
            c["US"] = c.pop("NO")

    ctx = run(edited(JOBS, rename))
    assert any("une_rt_m: left out US" in m for m in ctx.logs)
    for ident, column in ((mod.BRONZE, "eurostat_code"), (mod.FACT, "country_code")):
        found = {
            c for (c,) in ctx.rows(f"SELECT DISTINCT {column} FROM lakehouse.{ident} WHERE indicator LIKE 'unem%'")
        }
        assert not found & {"US", "USA", "NO", "NOR"} and found & {"SE", "SWE"}


def test_the_newest_euro_area_counts():
    assert source.euro_area(["DE", "EA", "EA9", "EA20", "EA21"]) == "EA21"
    assert source.euro_area(["DE", "EA", "EEA"]) == "EA"
    assert source.euro_area(["DE"]) is None


def test_an_edition_is_stored_once_and_a_newer_one_replaces_values(run):
    first = run()
    stored = first.rows("SELECT count(*) FROM lakehouse.brz_europe.values_raw")
    again = run()
    assert again.out[0].message == "these editions are loaded already" and again.rows(FACTS) == first.rows(FACTS)
    assert again.rows("SELECT count(*) FROM lakehouse.brz_europe.values_raw") == stored

    newer = run(with_value(YIELDS, 3.25, geo="SE", time="2026-10"))
    assert newer.out[0].message == "new editions of 1 figures"
    assert newer.rows(f"SELECT bond_yield_pct FROM {WIDE} WHERE country_code = 'SWE' AND month = '2026-10-01'") == [
        (3.25,)
    ]
    assert len(newer.rows(FACTS)) == len(first.rows(FACTS))


@pytest.mark.parametrize("value, reason", [("many", "not a number"), (-99, "impossible value")])
def test_bad_values_are_set_aside(run, value, reason):
    ctx = run(with_value(PRICES, value, **SWEDEN))
    assert ctx.rows("SELECT indicator, eurostat_code, month, value, reason FROM lakehouse.slv_europe.rejects") == [
        ("inflation_pct", "SE", "2026-10", str(value), reason)
    ]


def test_inflation_that_does_not_fit_the_index_stops_the_run(run):
    before = run().rows(FACTS)

    def shift(a):
        for time in a["dimension"]["time"]["category"]["index"]:
            a["value"][cell(a, **{**SWEDEN, "time": time})] = 9.9

    with pytest.raises(DataQualityError, match="do not fit together"):
        run(edited(PRICES, shift))
    assert Ctx(run.catalog, {}).rows(FACTS) == before


def test_a_run_that_fails_leaves_gold_alone(run):
    before = run().rows(FACTS)

    def broken(a):
        a["value"] = {k: "?" if int(k) % 7 == 0 else v for k, v in a["value"].items()}

    with pytest.raises(DataQualityError, match="broke a rule"):
        run(edited(PRICES, broken))
    with pytest.raises(DataQualityError, match="irt_lt_mcby_m has no values of bond_yield_pct"):
        run(edited(YIELDS, lambda a: a["value"].clear(), updated="2027-02-20T11:00:00+0100"))
    assert Ctx(run.catalog, {}).rows(FACTS) == before


def test_an_unknown_format_is_an_error():
    more = json.loads(json.dumps(ANSWERS[JOBS]))
    more["dimension"]["sex"]["category"]["index"] = {"F": 0}
    for text in ("<html>maintenance</html>", "[]", '{"id": ["geo"]}', json.dumps(more)):
        with pytest.raises(source.SourceError, match="une_rt_m in an unknown format"):
            source.parse(text, JOBS)


def test_the_question_names_every_line_once(run):
    asked = run().asked
    assert asked[JOBS].get_list("age") == ["TOTAL", "Y_LT25"] and asked[JOBS]["s_adj"] == "SA"
    assert asked[PRICES].get_list("unit") == ["RCH_A", "I25"] and len(asked[PRICES].get_list("coicop18")) == 5


def test_names_and_codes_are_unique():
    assert len({i.name for i in INDICATORS}) == len(INDICATORS) == 11
    for column in ("eurostat_code", "country_code", "country_name"):
        assert len({getattr(p, column) for p in PLACES}) == len(PLACES)
    assert sum(p.status == "EU member" for p in PLACES) == 27
    assert sum(p.euro_since is not None for p in PLACES) == 21
    assert dt.date.today().year >= max(p.euro_since or 0 for p in PLACES)
