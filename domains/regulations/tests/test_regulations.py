"""The regulations pipeline on real documents of the Federal Register: the rules of November 2026, a part of those of
November 2025, and what presidents signed from 2024 to 2026. ``live.py`` asks the source."""

from __future__ import annotations

import copy
import datetime as dt
import json
import re
import zipfile
from collections import Counter
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_regulations import pipeline as mod
from openlakehouse_regulations import source
from openlakehouse_regulations import transforms as sql
from pyiceberg.catalog.sql import SqlCatalog

FIXTURE = Path(__file__).parents[3] / "infra/compose/fixtures/us_regulations.zip"
with zipfile.ZipFile(FIXTURE) as z:
    FILES = {name.removesuffix(".json"): json.loads(z.read(name)) for name in z.namelist()}
GOLD, TODAY = "lakehouse.gld_regulations", dt.date(2026, 12, 27)
NOVEMBER = "rules 2026-11"


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    def __init__(self, catalog, **params):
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
        self.checks[f"{table}: {check}"] = bool(passed)
        return passed

    def lineage(self, sources, targets):
        pass


class Site:
    """The interface. A page has at most ``page`` documents, and ``asked`` lists the periods."""

    def __init__(self, page: int = 1000):
        self.files, self.page, self.asked, self.hide = copy.deepcopy(FILES), page, [], 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        q, path = request.url.params, request.url.path
        if path.endswith("/agencies.json"):
            return httpx.Response(200, json=self.files["agencies"])
        if path.endswith("/facets/monthly"):
            return httpx.Response(200, json=self.files[f"counts {q['conditions[type][]']}"])
        assert path.endswith("/documents.json") and set(q.get_list("fields[]")) == set(source.FIELDS)
        first = q["conditions[publication_date][gte]"]
        signed = q.get_list("conditions[type][]") == ["PRESDOCU"]
        name = f"presidential {first[:4]}" if signed else f"rules {first[:7]}"
        self.asked.append(name)
        found, at = self.files.get(name, []), (int(q["page"]) - 1) * self.page
        rows = found[: len(found) - self.hide][at : at + self.page]
        return httpx.Response(200, json={"count": len(found), "results": rows})


@pytest.fixture
def site():
    return Site()


@pytest.fixture
def run(tmp_path, site):
    catalog = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")

    def go(**params) -> Ctx:
        ctx = Ctx(catalog, **{"first_year": 2025, **params})
        ctx.loaded = mod.ingest(ctx, httpx.MockTransport(site), 0, TODAY)
        mod.refine(ctx)
        ctx.out = mod.build_gold(ctx, TODAY)
        assert all(ctx.checks.values()), ctx.checks
        return ctx

    go.catalog = catalog
    return go


def test_a_document_is_the_one_of_the_source(run):
    ctx = run()
    theirs = next(d for d in FILES[NOVEMBER] if d["document_number"] == "2026-22296")
    ((title, abstract, agency, department, published, effective, pages, significant, url),) = ctx.rows(
        "SELECT title, abstract, agency, department, published_on, effective_on, pages, is_significant, url "
        f"FROM {GOLD}.fct_document WHERE document_id = '2026-22296'"
    )
    assert (title, abstract, pages, significant, url) == tuple(
        theirs[k] for k in ("title", "abstract", "page_length", "significant", "html_url")
    )
    assert [published.isoformat(), effective.isoformat()] == [theirs["publication_date"], theirs["effective_on"]]
    assert (agency, department) == ("Agriculture Department, Forest Service", "Agriculture Department")
    assert ctx.rows(
        f"SELECT count(*) FROM {GOLD}.fct_document WHERE kind IN ('rule', 'proposed_rule') AND month(published_on) = 11"
    ) == [(len(FILES[NOVEMBER]) + len(FILES["rules 2025-11"]),)]


def test_executive_orders_are_counted_once(run):
    """The count of the numbers that the source gives. An order that was printed again is one order."""
    ctx = run()
    numbers = {
        (d["president"]["name"], d["executive_order_number"])
        for name, found in FILES.items()
        if name.startswith("presidential")
        for d in found
        if d["executive_order_number"]
    }
    said = Counter(president for president, _ in numbers)
    assert dict(ctx.rows(f"SELECT president, executive_orders FROM {GOLD}.dim_president")) == dict(said)
    again = ctx.rows(
        f"SELECT document_id, is_correction FROM {GOLD}.fct_document WHERE executive_order = (SELECT executive_order "
        f"FROM {GOLD}.fct_document WHERE document_id = '2026-03829') ORDER BY 1"
    )
    assert again == [("2026-03829", False), ("R1-2026-03829", True)]
    by_year = ctx.rows(
        f"SELECT president, executive_orders, is_complete FROM {GOLD}.fct_president_year WHERE year >= 2025 "
        "ORDER BY year, 1"
    )
    assert by_year == [("Donald Trump", 225, True), ("Joseph R. Biden Jr.", 14, True), ("Donald Trump", 73, False)]


def test_a_department_has_the_rules_of_its_agencies_once(run):
    ctx = run()
    of = {a["id"]: a for a in FILES["agencies"]}

    def above(i):
        return {i} | (above(of[i]["parent_id"]) if of[i]["parent_id"] else set())

    said = Counter()
    for d in FILES[NOVEMBER]:
        if d["type"] == "Rule" and not re.match("[A-Z]", d["document_number"]):
            said.update(set().union(*(above(a["id"]) for a in d["agencies"] if a.get("id"))))
    ours = ctx.rows(f"SELECT agency_id, rules FROM {GOLD}.fct_agency_year WHERE year = 2026 AND rules > 0")
    assert {int(i): n for i, n in ours} == dict(said)
    assert max(said.values()) > 40
    other = f"JOIN {GOLD}.dim_agency d USING (agency_id) WHERE f.agency <> d.agency"
    assert ctx.rows(f"SELECT f.agency FROM {GOLD}.fct_agency_year f {other}") == []


def test_months_are_those_of_the_source_and_the_open_one_is_marked(run):
    ctx = run()
    rows = ctx.rows(
        f"SELECT month, documents, documents_12_months, is_complete FROM {GOLD}.fct_usa_month WHERE kind = 'rule' "
        "ORDER BY 1"
    )
    theirs = {m: v["count"] for m, v in FILES["counts RULE"].items() if m >= "1995"}
    assert {m.isoformat(): n for m, n, _, _ in rows} == theirs
    assert rows[0][2] is None and rows[-2][2] == sum(list(theirs.values())[-13:-1])
    assert [r[3] for r in rows[-2:]] == [True, False]


def test_only_new_and_open_periods_are_asked_for_again(run, site):
    run()
    assert len(site.asked) == 33 + 24  # what presidents signed since 1994, and 24 months of rules
    site.asked.clear()
    changed = next(d for d in site.files[NOVEMBER] if d["type"] == "Proposed Rule" and d["comments_close_on"])
    changed["comments_close_on"] = "2027-06-30"  # more time for comments
    ctx = run()
    # Those that had nothing are asked for again, because nothing says that they were.
    assert {n for n in site.asked if n in FILES} == {NOVEMBER, "presidential 2026"}
    assert ctx.rows(
        f"SELECT comments_close_on FROM {GOLD}.fct_document WHERE document_id = '{changed['document_number']}'"
    ) == [(dt.date(2027, 6, 30),)]
    site.asked.clear()
    run(reload=True)
    assert set(FILES) - set(site.asked) == {"agencies", *(f"counts {k}" for k in source.COUNTED)}


def test_long_lists_come_in_pages(run, site):
    site.page = 100
    ctx = run()
    assert site.asked.count("presidential 2025") == 5
    assert ctx.rows(
        f"SELECT count(*) FROM {GOLD}.fct_document WHERE kind = 'proclamation' AND year(published_on) = 2025"
    )


def test_a_list_that_is_cut_off_stops_the_run(run, site):
    site.hide = 1
    with pytest.raises(source.SourceError, match=r"counts \d+ documents in presidential 2024, and gave \d+"):
        run()


def test_a_missing_executive_order_stops_the_run_and_gold_stays(run, site):
    run()
    before = run.catalog.load_table(mod.DOCUMENT).current_snapshot().snapshot_id
    found = site.files["presidential 2026"]
    lost = next(d for d in found if d["executive_order_number"] == "14440")
    found.remove(lost)
    with pytest.raises(DataQualityError, match="executive orders are there"):
        run()
    assert run.catalog.load_table(mod.DOCUMENT).current_snapshot().snapshot_id == before


def test_an_unknown_type_stops_the_run(run, site):
    site.files[NOVEMBER][0]["type"] = "Decree"
    with pytest.raises(DataQualityError, match="not known.*Decree"):
        run()


def test_odd_values_of_the_source_are_put_right(run, site):
    rows = site.files[NOVEMBER]
    rows[0]["page_length"] = -43002  # so in 1994
    rows[1]["title"] = "Airplanes \n of   Short Brothers"
    site.files["presidential 1994"] = [
        {**site.files["presidential 2024"][0], "document_number": "94-18679", "publication_date": day}
        for day in ("1994-07-29", "1994-08-03")
    ]
    ctx = run()
    ids = f"'{rows[0]['document_number']}', '{rows[1]['document_number']}'"
    found = ctx.rows(f"SELECT document_id, pages, title FROM {GOLD}.fct_document WHERE document_id IN ({ids})")
    by_id = {i: rest for i, *rest in found}
    assert by_id[rows[0]["document_number"]][0] is None
    assert by_id[rows[1]["document_number"]][1] == "Airplanes of Short Brothers"
    assert ctx.rows(f"SELECT document_id FROM {GOLD}.fct_document WHERE year(published_on) = 1994 ORDER BY 1") == [
        ("94-18679",),
        ("94-18679 1994-08-03",),
    ]


def test_every_kind_is_explained(run):
    ctx = run()
    assert {k for (k,) in ctx.rows(f"SELECT kind FROM {GOLD}.dim_kind")} == set(sql.KINDS)


@pytest.mark.parametrize("answer", [b"<html>", b"[]", b'{"count": 3}', b'{"count": 1, "results": [{"title": "x"}]}'])
def test_another_format_is_said(answer):
    part = source.parts(2026, TODAY)[-1]
    with source.client(httpx.MockTransport(lambda r: httpx.Response(200, content=answer))) as http:
        with pytest.raises(source.SourceError, match="Federal Register"):
            source.documents(http, "https://x.local", part, 0)


@pytest.mark.parametrize("year", [1994, 2100])
def test_a_wrong_first_year_is_refused(year):
    with pytest.raises(ValueError, match="first_year"):
        mod.pipeline.validate({"first_year": year})
    mod.pipeline.validate({"first_year": 1995})
