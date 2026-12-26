"""The complaints pipeline on answers of the CFPB that were recorded once (public domain)."""

from __future__ import annotations

import datetime as dt
import json
import re
import zipfile
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.config import get_settings
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_complaints import pipeline as mod
from openlakehouse_complaints import source
from openlakehouse_complaints.products import KEY_OF, PRODUCTS
from pyiceberg.catalog.sql import SqlCatalog

FIXTURE = Path(__file__).parents[3] / "infra/compose/fixtures/cfpb_complaints.zip"
GOLD = "lakehouse.gld_complaints"
PARAMS = {"years": 2, "end_year": 2025}


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    pipeline = "complaints_medallion"

    def __init__(self, catalog, params):
        self.catalog, self.params, self.run_id = catalog, params, f"r{id(self)}"
        self.checks = {}

    def sql(self, query):
        con = duckdb.connect()
        for name in set(re.findall(r"lakehouse\.(\w+\.\w+)", query)):
            con.register(name.replace(".", "__"), self.catalog.load_table(name).scan().to_arrow())
        return con.sql(re.sub(r"lakehouse\.(\w+)\.(\w+)", r"\1__\2", query)).to_arrow_table()

    def rows(self, query):
        return [tuple(r.values()) for r in self.sql(query).to_pylist()]

    def log(self, message, level="INFO"):
        pass

    def quality(self, table, check, passed, observed=None, expected=None, warn_only=False):
        self.checks[check] = bool(passed)
        return passed

    def lineage(self, sources, targets):
        pass


@pytest.fixture(scope="module")
def recorded():
    with zipfile.ZipFile(FIXTURE) as z:
        return z.read("answers.json")


@pytest.fixture
def run(tmp_path, monkeypatch, recorded):
    known = json.loads(recorded)

    def answer(request):
        q = request.url.params
        key = f"{q['date_received_min']} {q['date_received_max']} {q.get('product', '')}".strip()
        return httpx.Response(200, json=known[key]) if key in known else httpx.Response(404)

    monkeypatch.setattr(get_settings(), "complaints_url", "https://cfpb.test/")
    monkeypatch.setattr(source, "client", lambda: httpx.Client(transport=httpx.MockTransport(answer)))
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")

    def go(**params):
        ctx = Ctx(cat, mod.pipeline.resolve_params(PARAMS | params))
        ctx.outcomes = [step.fn(ctx) for step in mod.pipeline.steps]
        return ctx

    go.known = known
    return go


def test_from_the_answers_to_gold(run):
    ctx = run()
    assert all(ctx.checks.values()), ctx.checks
    total = sum(a["hits"]["total"]["value"] for k, a in run.known.items() if len(k.split()) == 2)
    for table in ("company", "product"):
        assert ctx.rows(f"SELECT sum(complaints)::BIGINT FROM {GOLD}.fct_{table}_quarter") == [(total,)]
    # A few in a million name no problem.
    ((issues,),) = ctx.rows(f"SELECT sum(complaints)::BIGINT FROM {GOLD}.fct_issue_quarter")
    assert 0.9999 * total < issues < total
    top = ctx.rows(
        f"SELECT company FROM {GOLD}.fct_company_quarter WHERE product_key = 'credit_reporting' "
        "GROUP BY 1 ORDER BY sum(complaints) DESC LIMIT 3"
    )
    assert {c[0][:7].upper() for c in top} == {"EQUIFAX", "EXPERIA", "TRANSUN"}
    ((growth, before, now),) = ctx.rows(
        f"SELECT n.change_1y_pct, b.complaints AS before, n.complaints AS now FROM {GOLD}.fct_product_quarter n "
        f"JOIN {GOLD}.fct_product_quarter b USING (product_key) WHERE product_key = 'mortgage' "
        "AND n.quarter_end = DATE '2025-06-30' AND b.quarter_end = DATE '2024-06-30'"
    )
    assert growth == pytest.approx(100 * (now / before - 1)) and before > 3000
    assert ctx.rows(
        f"SELECT count(*) FROM {GOLD}.fct_product_quarter WHERE change_1y_pct IS NOT NULL "
        "AND quarter_end < '2025-01-01'"
    ) == [(0,)]


def test_states_can_be_compared(run):
    ctx = run()
    ((people, each, complaints),) = ctx.rows(
        f"SELECT population, per_100k_people, complaints FROM {GOLD}.fct_state_quarter JOIN {GOLD}.dim_state "
        "USING (state_code) WHERE state = 'Texas' AND product_key = 'mortgage' AND quarter_end = '2025-12-31'"
    )
    assert each == pytest.approx(1e5 * complaints / people) and 3e7 < people < 3.3e7
    assert ctx.rows(f"SELECT kind, count(*) FROM {GOLD}.dim_state GROUP BY 1 ORDER BY 1") == [
        ("associated", 3),
        ("military", 3),
        ("state", 51),
        ("territory", 6),
    ]


def test_a_quarter_that_is_asked_for_again_is_replaced(run):
    run()
    whole = run.known["2025-10-01 2025-12-31"]
    whole["hits"]["total"]["value"] -= whole["aggregations"]["product"]["product"]["buckets"].pop()["doc_count"]
    products = len(whole["aggregations"]["product"]["product"]["buckets"])
    ctx = run(years=1)
    rows = ctx.rows(f"SELECT quarter_end, count(*) FROM {GOLD}.fct_product_quarter GROUP BY 1 ORDER BY 1")
    assert len(rows) == 8 and rows[-1][1] <= products


def test_numbers_that_do_not_add_up_stop_the_run(run):
    run.known["2025-10-01 2025-12-31 Mortgage"]["aggregations"]["company"]["company"]["buckets"][0]["doc_count"] += 1
    with pytest.raises(DataQualityError, match="do not add up"):
        run(years=1)


def test_a_new_product_is_kept_apart(run):
    text = json.dumps(run.known).replace("Mortgage", "Moon loan")
    run.known.clear()
    run.known.update(json.loads(text))
    ctx = run(years=1)
    assert not ctx.checks["every product is known"]
    assert ctx.rows(f"SELECT count(*) FROM {GOLD}.fct_product_quarter WHERE product_key = 'other'") == [(4,)]


def test_other_formats_are_refused():
    def asked(body):
        http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=body)))
        return source.ask(http, "https://cfpb.test/", dt.date(2025, 1, 1), dt.date(2025, 3, 31))

    with pytest.raises(source.SourceError, match="does not know"):
        asked({"hits": []})
    with pytest.raises(source.SourceError, match="not exact"):
        asked({"hits": {"total": {"value": 10000, "relation": "gte"}}})
    cut = {"product": {"product": {"sum_other_doc_count": 5, "buckets": []}}}
    with pytest.raises(source.SourceError, match="cut off"):
        asked({"hits": {"total": {"value": 1, "relation": "eq"}}, "aggregations": cut})


def test_only_quarters_that_are_over():
    def ends(day, **p):
        return [str(e) for _, e in mod.wanted({"years": 1} | p, day)]

    assert ends(dt.date(2026, 12, 26)) == ["2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"]
    assert ends(dt.date(2026, 10, 15))[-1] == "2026-06-30"
    assert ends(dt.date(2027, 1, 5))[-1] == "2026-09-30"
    assert ends(dt.date(2026, 12, 26), end_year=2012, years=5)[0] == "2012-03-31"
    for wrong in ({"years": 0}, {"end_year": 2011}):
        with pytest.raises(ValueError):
            mod.check(mod.pipeline.resolve_params(wrong))


def test_every_name_of_the_cfpb_has_one_product():
    assert len(KEY_OF) == sum(len(names) for *_, names in PRODUCTS.values())
