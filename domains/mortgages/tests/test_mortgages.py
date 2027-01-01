"""The mortgages pipeline on real answers of the HMDA service for 2024 and 2025: all states and 12 large lenders.
``live.py`` asks the service."""

from __future__ import annotations

import csv
import datetime as dt
import io
import re
import zipfile
from collections import Counter
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse.pipelines.download import SourceError
from openlakehouse_mortgages import pipeline as mod
from openlakehouse_mortgages.names import SPLITS
from pyiceberg.catalog.sql import SqlCatalog

with zipfile.ZipFile(Path(__file__).parents[3] / "infra/compose/fixtures/mortgages.zip") as z:
    COUNTS = list(csv.DictReader(io.StringIO(z.read("counts.csv").decode())))
    LENDERS = list(csv.DictReader(io.StringIO(z.read("lenders.csv").decode())))
GOLD = "lakehouse.gld_mortgages"


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    def __init__(self, catalog, **params):
        self.catalog, self.params, self.run_id = catalog, params, f"r{id(self)}"
        self.checks, self.asked = {}, Counter()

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
        pass


def service(ctx, counts=COUNTS, stop_after: int | None = None):
    """Answers like the service, from the recorded rows."""
    found = {}
    for r in counts:
        row = {r["split"]: r["part"], "actions_taken": r["action"], "count": int(r["loans"]), "sum": float(r["amount"])}
        found.setdefault((r["year"], r["state"], r["lei"], r["split"]), []).append(row)

    def answer(r: httpx.Request) -> httpx.Response:
        q = dict(r.url.params)
        year = q["years"]
        ctx.asked[year] += 1
        if stop_after is not None and sum(ctx.asked.values()) > stop_after:
            return httpx.Response(500)
        if year not in {x["year"] for x in LENDERS}:
            return httpx.Response(400, json={"message": "must provide years in the range of the data"})
        if r.url.path.endswith("/filers"):
            rows = [
                {"lei": x["lei"], "name": x["name"], "count": int(x["records"])} for x in LENDERS if x["year"] == year
            ]
            return httpx.Response(200, json={"institutions": rows})
        (split,) = set(q) & set(SPLITS)
        assert r.url.path.endswith("/view/aggregations") == ("states" in q or "leis" in q)
        rows = found.get((year, q.get("states", ""), q.get("leis", ""), split), [])
        return httpx.Response(200, json={"aggregations": rows})

    return httpx.MockTransport(answer)


def ingest(ctx, **kwargs):
    return mod.ingest(ctx, service(ctx, **kwargs), 0, dt.date(2026, 12, 28))


@pytest.fixture(scope="module")
def loaded(tmp_path_factory):
    path = tmp_path_factory.mktemp("mortgages")
    ctx = Ctx(SqlCatalog("t", uri=f"sqlite:///{path}/c.db", warehouse=f"file://{path}/wh"))
    ctx.first = ingest(ctx)
    mod.refine(ctx)
    ctx.out = mod.build_gold(ctx)
    return ctx


@pytest.fixture
def fresh(tmp_path):
    return Ctx(SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"))


def recorded(action: str, **where) -> int:
    return sum(int(r["loans"]) for r in COUNTS if r["action"] in action and all(r[k] == v for k, v in where.items()))


def test_the_country_is_what_the_service_counted(loaded):
    assert all(loaded.checks.values()), loaded.checks
    here = {"year": "2025", "state": "", "lei": "", "split": "loan_purposes"}
    made, denied, decided = (recorded(x, **here) for x in ("1", "3", "123"))
    ((loans, no, pct, purchase, applications),) = loaded.rows(
        f"SELECT loans, denied, denied_pct, purchase_loans, applications FROM {GOLD}.fct_year WHERE year = 2025"
    )
    assert (loans, no, pct) == (made, denied, round(100 * denied / decided, 2))
    assert purchase == recorded("1", **here, part="1")
    assert applications == recorded("1234578", **here), "a loan bought from another lender is no application"
    assert loaded.rows(f"SELECT year, purchase_change_1y_pct IS NULL FROM {GOLD}.fct_year") == [
        (2024, True),
        (2025, False),
    ]


def test_every_state_and_group(loaded):
    assert loaded.rows(f"SELECT count(*), count(DISTINCT state_name) FROM {GOLD}.fct_state_year") == [(104, 52)]
    assert loaded.rows(
        f"SELECT count(*) FROM (SELECT year, divided_by, sum(share_pct) AS s FROM {GOLD}.fct_group_year GROUP BY ALL) "
        "WHERE abs(s - 100) > 0.1"
    ) == [(0,)]
    asian = recorded("1", year="2025", state="CA", lei="", split="races", part="Asian")
    assert loaded.rows(
        f"SELECT loans FROM {GOLD}.fct_state_group_year WHERE state_name = 'California' AND year = 2025 "
        "AND divided_by = 'Race' AND group_name = 'Asian'"
    ) == [(asian,)]


def test_the_largest_lenders(loaded):
    ((name, share, loans),) = loaded.rows(
        f"SELECT lender, share_pct, loans FROM {GOLD}.fct_lender_year WHERE year = 2025 AND lender_rank = 1"
    )
    ((country,),) = loaded.rows(f"SELECT loans FROM {GOLD}.fct_year WHERE year = 2025")
    assert "rocket" in name.lower() and share == round(100 * loans / country, 2)
    assert loaded.rows(
        f"SELECT count(*) FROM {GOLD}.fct_lender_year f LEFT JOIN {GOLD}.dim_lender d USING (lei) WHERE d.lei IS NULL"
    ) == [(0,)]


def test_only_a_year_that_changed_is_read_again(fresh):
    ingest(fresh)
    first, fresh.asked = fresh.asked, Counter()
    assert first["2025"] == first["2024"] > 300
    assert ingest(fresh).rows_out == 0
    assert set(fresh.asked.values()) == {1}
    fresh.asked.clear()
    more = [dict(r) for r in COUNTS]
    row = next(r for r in more if r["year"] == "2024" and not r["state"] and not r["lei"] and r["part"] == "1")
    row["loans"] = str(int(row["loans"]) + 1)
    out = ingest(fresh, counts=more)
    assert out.message.endswith("of 2024") and fresh.asked["2025"] == 1 < fresh.asked["2024"]


def test_a_run_that_stops_goes_on_where_it_was(fresh):
    ingest(fresh)
    asked = sum(fresh.asked.values())
    again = Ctx(fresh.catalog)
    for name in (mod.COUNTS_RAW, mod.LENDERS_RAW):
        fresh.catalog.drop_table(name)
    with pytest.raises(SourceError):
        ingest(again, stop_after=asked - 100)
    assert again.rows(f"SELECT DISTINCT year FROM lakehouse.{mod.COUNTS_RAW}") == [(2024,)]
    rest = Ctx(fresh.catalog)
    assert ingest(rest).message.endswith("of 2025") and rest.asked["2024"] == 1


def test_a_missing_state_stops_the_run_and_gold_stays(fresh):
    ingest(fresh, counts=[r for r in COUNTS if not (r["state"] == "TX" and r["year"] == "2025")])
    with pytest.raises(DataQualityError, match="103 of 104"):
        mod.refine(fresh)
    assert not fresh.catalog.table_exists(mod.COUNTS)


def test_splits_that_do_not_agree_stop_the_run(fresh):
    ingest(fresh, counts=[r for r in COUNTS if not (r["split"] == "sexes" and r["part"] == "Joint")])
    with pytest.raises(DataQualityError, match="totals differ"):
        mod.refine(fresh)


@pytest.mark.parametrize(
    ("answer", "words"),
    [
        (httpx.Response(400, json={"message": "invalid actions_taken"}), "refused the question"),
        (httpx.Response(200, json={"numbers": []}), "another form"),
        (
            httpx.Response(
                200, json={"aggregations": [{"loan_purposes": "9", "actions_taken": "1", "count": 1, "sum": 1.0}]}
            ),
            "unknown values of loan_purposes: 9",
        ),
        (httpx.Response(400, json={"message": "must provide years in the range"}), "no year since 2018"),
    ],
)
def test_another_answer_of_the_service_is_an_error(fresh, answer, words):
    with pytest.raises(SourceError, match=words):
        mod.ingest(fresh, httpx.MockTransport(lambda r: answer), 0, dt.date(2018, 12, 28))


def test_the_tables_say_what_the_figures_cannot_say():
    for ident in (mod.GROUP, mod.STATE_GROUP):
        assert "do not know the income" in mod.GOLD[ident][1]
