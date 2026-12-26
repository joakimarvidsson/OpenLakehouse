"""The debt pipeline on the Treasury's own rows of 2024 to 2026 (work of the US government, free of copyright in the
United States). ``live.py`` asks the Treasury itself."""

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
from openlakehouse_debt import pipeline as mod
from openlakehouse_debt import source
from pyiceberg.catalog.sql import SqlCatalog

with zipfile.ZipFile(Path(__file__).parents[3] / "infra/compose/fixtures/us_debt.zip") as z:
    RECORDS = {n.removesuffix(".json"): json.loads(z.read(n)) for n in z.namelist()}
DAY, MONTH, RATE, INTEREST = "debt_to_penny", "mspd_table_1", "avg_interest_rates", "interest_expense"
ACCRUED = "ACCRUED INTEREST EXPENSE"
FACTS = "SELECT * FROM lakehouse.gld_debt.fct_security_month ORDER BY ALL"


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    pipeline = "debt_medallion"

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


@pytest.fixture
def run(tmp_path, monkeypatch):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    fetch = source.fetch

    def go(records=RECORDS, from_year=2024):
        asked = []

        def answer(r: httpx.Request) -> httpx.Response:
            q = r.url.params
            name, since, page, size = (
                r.url.path.rsplit("/", 1)[1],
                q["filter"].removeprefix("record_date:gte:"),
                int(q["page[number]"]),
                int(q["page[size]"]),
            )
            assert set(q["sort"].split(",")) <= set(q["fields"].split(","))  # the service answers 404 otherwise
            asked.append(f"{name} {since} {page}")
            hit = [x for x in records[name] if x["record_date"] >= since]
            pages = -(-len(hit) // size)
            return httpx.Response(
                200, json={"data": hit[(page - 1) * size : page * size], "meta": {"total-pages": pages}}
            )

        monkeypatch.setattr(source, "fetch", lambda url, first: fetch(url, first, httpx.MockTransport(answer), 0))
        ctx = Ctx(cat, {"from_year": from_year})
        ctx.out = [s.fn(ctx) for s in mod.pipeline.steps]
        ctx.asked = asked
        return ctx

    go.catalog = cat
    return go


def edited(name: str, where: dict[str, str], new: dict[str, str]) -> dict[str, list[dict[str, str]]]:
    hit = [r for r in RECORDS[name] if where.items() <= r.items()]
    assert len(hit) == 1
    return {**RECORDS, name: [{**r, **new} if r is hit[0] else r for r in RECORDS[name]]}


def test_the_debt_by_day(run):
    ctx = run()
    # Against the Treasury's own page: $40,833,934,536,082.87 on December 23, 2026.
    assert ctx.rows(
        "SELECT total_usd, round(total_usd - public_usd - government_usd, 2), change_1d_usd, change_1y_pct "
        "FROM lakehouse.gld_debt.fct_debt_day WHERE record_date = '2026-12-23'"
    ) == [(40833934536082.87, 0.0, -31132213595.13, 6.41)]
    assert ctx.rows("SELECT min(record_date) FROM lakehouse.gld_debt.fct_debt_day WHERE change_1y_usd IS NOT NULL") == [
        (dt.date(2025, 1, 2),)
    ]
    assert all(ctx.checks.values()), ctx.checks
    assert ctx.rows("SELECT count(*) FROM lakehouse.slv_debt.rejects") == [(0,)]


def test_the_debt_by_security_joins_to_its_name_and_has_its_interest(run):
    ctx = run()
    assert ctx.rows(
        "SELECT d.security, d.kind, d.is_marketable, f.share_pct, f.avg_rate_pct, "
        "round(f.interest_a_year_usd / 1e9, 1) FROM lakehouse.gld_debt.fct_security_month f "
        "JOIN lakehouse.gld_debt.dim_security d USING (security_key) WHERE f.month_end = '2026-11-30' "
        "ORDER BY f.total_usd DESC LIMIT 3"
    ) == [
        ("Notes", "2 to 10 years", True, 40.141, 3.451, 566.7),
        ("Government Account Series", "Not traded", False, 19.975, 3.633, 296.8),
        ("Bills", "Up to 1 year", True, 18.6, 4.101, 312.0),
    ]
    facts, joined = ctx.rows(
        "SELECT count(*) FROM lakehouse.gld_debt.fct_security_month UNION ALL SELECT count(*) FROM "
        "lakehouse.gld_debt.fct_security_month JOIN lakehouse.gld_debt.dim_security USING (security_key)"
    )
    assert facts == joined and facts[0] > 350
    assert ctx.rows(  # the lines with totals are not counted a second time
        "SELECT round(sum(share_pct)) FROM lakehouse.gld_debt.fct_security_month WHERE month_end = '2026-11-30'"
    ) == [(100.0,)]
    assert ctx.rows(
        "SELECT DISTINCT security_key FROM lakehouse.gld_debt.fct_security_month WHERE avg_rate_pct IS NULL"
    ) == [("other",)]


def test_later_runs_ask_for_two_years_and_corrections_count(run):
    first = run()
    where = {"record_date": "2026-11-30", "security_desc": "Treasury Bills"}
    ctx = run(edited(RATE, where, {"avg_interest_rate_amt": "4.2"}), from_year=None)
    assert ctx.asked == [f"{n} 2025-01-01 1" for n in (DAY, MONTH, RATE, INTEREST)]
    assert ctx.rows(
        "SELECT avg_rate_pct FROM lakehouse.gld_debt.fct_security_month "
        "WHERE security_key = 'bills' AND month_end = '2026-11-30'"
    ) == [(4.2,)]
    assert len(ctx.rows(FACTS)) == len(first.rows(FACTS))


def test_the_same_rows_again_change_nothing(run):
    assert run().rows(FACTS) == run().rows(FACTS)


def test_every_page_is_read(run, monkeypatch):
    monkeypatch.setattr(source, "PAGE", 200)
    ctx = run()
    assert [a for a in ctx.asked if a.startswith(DAY)] == [f"{DAY} 2024-01-01 {p}" for p in (1, 2, 3, 4)]
    assert ctx.rows("SELECT count(*) FROM lakehouse.gld_debt.fct_debt_day") == [(len(RECORDS[DAY]),)]


@pytest.mark.parametrize(
    "name, where, new, reason",
    [
        (DAY, {"record_date": "2026-12-22"}, {"tot_pub_debt_out_amt": "null"}, "not a number"),
        (DAY, {"record_date": "2026-12-22"}, {"intragov_hold_amt": "1.00"}, "the parts are not the total"),
        (DAY, {"record_date": "2026-12-22"}, {"record_date": "2026-13-22"}, "unreadable date"),
        (
            RATE,
            {"record_date": "2026-11-30", "security_desc": "Treasury Bills"},
            {"avg_interest_rate_amt": "410"},
            "impossible rate",
        ),
        (
            MONTH,
            {"record_date": "2026-11-30", "security_class_desc": "Other"},
            {"total_mil_amt": "-5"},
            "impossible amount",
        ),
    ],
)
def test_bad_rows_are_set_aside(run, name, where, new, reason):
    ctx = run(edited(name, where, new))
    ((dataset, record, why),) = ctx.rows("SELECT dataset, record, reason FROM lakehouse.slv_debt.rejects")
    assert why == reason and new.items() <= json.loads(record).items()
    assert dataset == {DAY: "day", MONTH: "month", RATE: "rate"}[name]


def test_securities_that_do_not_add_up_stop_the_run(run):
    before = run().rows(FACTS)
    # September 30, 2026 is a working day, so the two tables can be compared.
    where = {"record_date": "2026-09-30", "security_class_desc": "Notes"}
    with pytest.raises(DataQualityError, match="do not fit together"):
        run(edited(MONTH, where, {"total_mil_amt": "1000000"}))
    assert Ctx(run.catalog, {}).rows(FACTS) == before


def test_what_the_interest_really_costs(run):
    ctx = run()
    # Against the Treasury's own sum since October: $1,360.4 billion in the financial year 2026.
    ((year, twelve, to_date, parts),) = ctx.rows(
        "SELECT fiscal_year, interest_12m_usd, fiscal_year_to_date_usd, round(interest_usd - public_usd - "
        "government_usd, 1) FROM lakehouse.gld_debt.fct_interest_month WHERE month_end = '2026-09-30'"
    )
    assert (year, twelve, abs(parts)) == (2026, to_date, 0.0) and round(twelve / 1e9, 1) == 1360.4
    assert ctx.rows(
        "SELECT min(month_end) FILTER (interest_12m_usd IS NOT NULL), min(month_end) FILTER (change_1y_pct IS NOT NULL)"
        ", min(fiscal_year) FILTER (month(month_end) = 10), count(*) FROM lakehouse.gld_debt.fct_interest_month"
    ) == [(dt.date(2024, 12, 31), dt.date(2025, 12, 31), 2025, 35)]


def test_an_installation_without_the_interest_gets_all_of_it(run):
    run()
    for table in (mod.INTEREST, mod.FACT_INTEREST):  # as an installation from before ADR-0131 is
        run.catalog.drop_table(table)
    ctx = run(from_year=None)
    assert ctx.asked == [f"{n} 2025-01-01 1" for n in (DAY, MONTH, RATE)] + [f"{INTEREST} 1993-01-01 1"]
    assert ctx.rows("SELECT count(*) FROM lakehouse.gld_debt.fct_interest_month") == [(35,)]


def test_interest_that_does_not_add_up_stops_the_run(run):
    before = run().rows(FACTS)
    where = {"record_date": "2026-09-30", "expense_type_desc": "Treasury Notes", "expense_group_desc": ACCRUED}
    with pytest.raises(DataQualityError, match="of the months and of the financial year"):
        run(edited(INTEREST, where, {"month_expense_amt": "1.00"}))
    assert Ctx(run.catalog, {}).rows(FACTS) == before


def test_interest_that_cannot_be_read_is_never_left_out_of_a_sum(run):
    where = {"record_date": "2026-09-30", "expense_type_desc": "Treasury Notes", "expense_group_desc": ACCRUED}
    broken = edited(INTEREST, where, {"month_expense_amt": "null"})
    with pytest.raises(DataQualityError, match="of the months and of the financial year"):
        run(broken)
    run()
    ctx = run(broken)  # the good row of the run before stays
    assert ctx.rows("SELECT DISTINCT dataset, reason FROM lakehouse.slv_debt.rejects") == [("interest", "not a number")]
    assert ctx.rows(
        "SELECT round(interest_12m_usd / 1e9, 1) FROM lakehouse.gld_debt.fct_interest_month "
        "WHERE month_end = '2026-09-30'"
    ) == [(1360.4,)]


def test_a_new_kind_of_security_needs_no_change(run):
    where = {"record_date": "2026-11-30", "security_class_desc": "Floating Rate Notes"}
    ctx = run(edited(MONTH, where, {"security_class_desc": "Century Bonds"}))
    assert ctx.rows(
        "SELECT security, kind, months FROM lakehouse.gld_debt.dim_security WHERE security_key = 'century_bonds'"
    ) == [("Century Bonds", "Other", 1)]


def test_a_table_without_rows_stops_the_run(run):
    before = run().rows(FACTS)
    with pytest.raises(DataQualityError, match="no rows since 2024 in: month"):
        run({**RECORDS, MONTH: []})
    assert Ctx(run.catalog, {}).rows(FACTS) == before


def test_an_unknown_format_is_an_error():
    for text in ("<html>maintenance</html>", '{"error": "no"}', "[]"):
        with pytest.raises(source.SourceError, match="is not its table of debt"):
            source.parse(text, "day")
    with pytest.raises(source.SourceError, match="without the columns debt_held_public_amt"):
        source.parse('{"data": [{"record_date": "2026-12-23"}], "meta": {"total-pages": 1}}', "day")


def test_parameters():
    assert mod.pipeline.resolve_params({}) == {"from_year": None}
    for bad in (1992, 2999):
        with pytest.raises(ValueError, match="from_year must be"):
            mod.pipeline.resolve_params({"from_year": bad})
