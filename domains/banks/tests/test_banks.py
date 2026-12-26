"""The US banks pipeline on rows recorded from the FDIC: some 60 banks since 2015 and the failures since 2008, values
unchanged. ``live.py`` asks the FDIC itself."""

from __future__ import annotations

import copy
import datetime as dt
import importlib.util
import json
import re
import zipfile
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_banks import pipeline as mod
from openlakehouse_banks import source
from pyiceberg.catalog.sql import SqlCatalog

FIXTURES = Path(__file__).parents[3] / "infra/compose/fixtures"
with zipfile.ZipFile(FIXTURES / "fdic_banks.zip") as z:
    DATA = {n: json.loads(z.read(f"{n}.json")) for n in ("financials", "institutions", "failures")}
_spec = importlib.util.spec_from_file_location("synthetic_api_fdic", FIXTURES / "synthetic_api.py")
_api = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_api)
GOLD = "lakehouse.gld_us_banks"
SVB = 24735
BUILT = (
    f"SELECT count(*), sum(assets_usd::DECIMAL(38, 2)), sum(deposits_usd::DECIMAL(38, 2)) FROM {GOLD}.fct_bank_quarter"
)


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    pipeline = "us_banks_medallion"

    def __init__(self, catalog, params):
        self.catalog, self.params, self.run_id = catalog, params, f"r{id(self)}"
        self.checks, self.edges, self.logs = {}, [], []

    def sql(self, query):
        con = duckdb.connect()
        for name in set(re.findall(r"lakehouse\.(\w+\.\w+)", query)):
            con.register(name.replace(".", "__"), self.catalog.load_table(name).scan().to_arrow())
        return con.sql(re.sub(r"lakehouse\.(\w+)\.(\w+)", r"\1__\2", query)).to_arrow_table()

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
def run(tmp_path, monkeypatch):
    monkeypatch.setattr(source, "PAGE", 400)  # so that lists take several pages
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")

    def go(data=DATA, from_year=2022, spoil=lambda body: body):
        asked = []

        def answer(r: httpx.Request) -> httpx.Response:
            asked.append(dict(r.url.params) | {"dataset": r.url.path.rsplit("/", 1)[1]})
            return httpx.Response(200, json=spoil(_api.fdic_answer(data[asked[-1]["dataset"]], asked[-1])))

        ctx = Ctx(cat, {"from_year": from_year})
        first, *others = mod.pipeline.steps
        ctx.asked = asked
        ctx.out = [first.fn(ctx, httpx.MockTransport(answer), 0), *(s.fn(ctx) for s in others)]
        return ctx

    go.catalog = cat
    return go


def edited(dataset: str, change, edition: str = "corrected"):
    """The data with some rows of one list changed, as in another edition. ``change`` gets a row to change."""
    data = {**DATA, dataset: copy.deepcopy(DATA[dataset])}
    for row in data[dataset]["rows"]:
        change(row)
    assert data[dataset]["rows"] != DATA[dataset]["rows"]
    data[dataset]["edition"] = edition
    return data


def of(bank: int, quarter: str, **new):
    return lambda r: r.update(new) if (r["CERT"], r["REPDTE"]) == (bank, quarter) else None


def test_a_bank_before_it_failed(run):
    """What is known of Silicon Valley Bank at the end of 2022: deposits that were not insured, and losses that the
    books did not show and that were as large as all that belonged to the owners."""
    ctx = run()
    assert all(ctx.checks.values()), ctx.checks
    assert ctx.rows(
        "SELECT assets_usd, uninsured_pct, hidden_loss_usd, hidden_loss_pct_of_equity, deposits_change_1q_pct "
        f"FROM {GOLD}.fct_bank_quarter WHERE bank_id = {SVB} ORDER BY quarter_end DESC LIMIT 1"
    ) == [(209_026e6, 93.877, 15_159e6, 98.078, -1.957)]
    assert ctx.rows(
        "SELECT b.city, s.state_name, b.is_active, f.failed_on, f.kind, f.how_resolved, f.loss_usd > 1e10, "
        f"b.closed_on = f.failed_on, b.last_quarter FROM {GOLD}.fct_bank_failure f JOIN {GOLD}.dim_bank b "
        f"USING (bank_id) JOIN {GOLD}.dim_state s ON s.state_code = b.state_code WHERE f.bank_id = {SVB}"
    ) == [
        ("Santa Clara", "California", False, dt.date(2023, 3, 10), "failure", "Sold with all deposits", True, True)
        + (dt.date(2022, 12, 31),)
    ]


def test_every_fact_joins_to_the_location_dimension(run):
    ctx = run()
    for fact, more in (("fct_bank_quarter", ""), ("fct_bank_failure", " WHERE bank_id IS NOT NULL")):
        ((facts,),) = ctx.rows(f"SELECT count(*) FROM {GOLD}.{fact}{more}")
        assert facts > 500
        assert ctx.rows(
            f"SELECT count(*) FROM (SELECT bank_id FROM {GOLD}.{fact}{more}) JOIN {GOLD}.dim_bank USING (bank_id) "
            f"JOIN {GOLD}.dim_state USING (state_code)"
        ) == [(facts,)]
    ((lat, lon),) = ctx.rows(f"SELECT latitude, longitude FROM {GOLD}.dim_bank WHERE bank_id = {SVB}")
    assert (round(lat), round(lon)) == (37, -122)
    assert ctx.rows(f"SELECT state_name, kind FROM {GOLD}.dim_state WHERE state_code IN ('NY', 'PR') ORDER BY 1") == [
        ("New York", "state"),
        ("Puerto Rico", "territory"),
    ]


def test_a_bank_that_is_not_in_the_list_gets_what_its_reports_say(run):
    ctx = run(from_year=2019)
    assert 28807 not in {r["CERT"] for r in DATA["institutions"]["rows"]}
    ((name, state, active, last),) = ctx.rows(
        f"SELECT bank_name, state_code, is_active, last_quarter FROM {GOLD}.dim_bank WHERE bank_id = 28807"
    )
    assert name and len(state) == 2 and not active and last == dt.date(2020, 3, 31)


def test_early_failures_have_no_number_of_the_bank(run):
    ctx = run()
    rows = ctx.rows(f"SELECT bank_id, acquirer, loss_usd FROM {GOLD}.fct_bank_failure WHERE failed_on < '1936-01-01'")
    assert len(rows) == 34 and rows[0][0] is None and "0" not in {r[1] for r in rows}


def test_small_banks_do_not_report_what_is_not_insured(run):
    ctx = run()
    ((small, reported),) = ctx.rows(
        f"SELECT count(*), count(uninsured_pct) FROM {GOLD}.fct_bank_quarter WHERE assets_usd < 5e8"
    )
    assert small > 50 and reported == 0


def test_only_new_and_corrected_quarters_are_asked_for(run):
    first = run()
    quarters = [a["filters"] for a in first.asked if "filters" in a]
    assert len(quarters) == len(set(quarters)) == 19 and all("INSFDIC:1" in q for q in quarters)
    assert sum(a["dataset"] == "institutions" for a in first.asked) > 2  # pages
    again = run()
    assert again.out[0].message == "these editions are loaded already" and len(again.asked) == 3
    assert again.rows(BUILT) == first.rows(BUILT)
    newer = run(edited("financials", of(628, "20260930", ASSET=1000, EQ=100, EQV=10)))
    assert len({a["filters"] for a in newer.asked if "filters" in a}) == mod.REVISED
    assert newer.rows(
        f"SELECT max(assets_usd) FROM {GOLD}.fct_bank_quarter WHERE bank_id = 628 AND quarter_end = '2026-09-30'"
    ) == [(1e6,)]
    count = "SELECT count(*) FROM lakehouse.brz_us_banks.financials_raw"
    assert newer.rows(count) == first.rows(count)
    older = run(edited("financials", of(628, "20260930", ASSET=1000, EQ=100, EQV=10)), from_year=2021)
    assert len({a["filters"] for a in older.asked if "filters" in a}) == 4  # the year before, nothing else


@pytest.mark.parametrize(
    "new, reason",
    [
        ({"ASSET": "many"}, "not a number"),
        ({"ASSET": 0}, "no assets"),
        ({"DEP": -5}, "impossible deposits"),
        ({"CERT": "x"}, "unreadable number of the bank"),
    ],
)
def test_bad_rows_are_set_aside(run, new, reason):
    ctx = run(edited("financials", of(628, "20260930", **new)))
    assert ctx.rows("SELECT dataset, reason FROM lakehouse.slv_us_banks.rejects") == [("financials", reason)]


def test_a_failure_with_an_unknown_outcome_is_set_aside(run):
    ctx = run(edited("failures", lambda r: r.update(RESTYPE1="XX") if r["CERT"] == SVB else None))
    assert ctx.rows("SELECT dataset, reason FROM lakehouse.slv_us_banks.rejects") == [("failures", "unknown outcome")]


def test_columns_that_mean_something_else_stop_the_run(run):
    before = run().rows(BUILT)
    with pytest.raises(DataQualityError, match="do not fit together"):
        run(edited("financials", of(628, "20260930", EQV=50)))
    with pytest.raises(DataQualityError, match="broke a rule"):
        run(edited("financials", lambda r: r.update(ASSET="?") if r["REPDTE"] > "2026" else None, "third"))
    fewer = {**DATA, "institutions": {"edition": "fewer", "rows": DATA["institutions"]["rows"][:9]}}
    with pytest.raises(DataQualityError, match="sent 9 institutions"):
        run(fewer)
    assert Ctx(run.catalog, {}).rows(BUILT) == before


def test_answers_that_are_not_whole_are_an_error(run):
    def short(body):
        return body | {"data": body["data"][:-1] if len(body["data"]) > 1 else body["data"]}

    with pytest.raises(source.SourceError, match="and sent"):
        run(spoil=lambda b: b | {"meta": b["meta"] | {"total": 10**6}} if len(b["data"]) != 1 else b)
    with pytest.raises(source.SourceError, match="another format"):
        run(spoil=lambda b: {"error": "maintenance"})
    with pytest.raises(source.SourceError, match="have no EQV any more"):
        run(edited("financials", lambda r: r.pop("EQV", None)))
    assert run(spoil=short).rows(BUILT) == run().rows(BUILT)  # a page that is short is asked for again


def test_the_first_year_is_checked():
    for year in (1983, 2999):
        with pytest.raises(ValueError, match="from_year"):
            mod.pipeline.validate({"from_year": year})
    assert mod.quarters(2025, "20260630") == ["20250331", "20250630", "20250930", "20251231", "20260331", "20260630"]
