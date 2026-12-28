"""The medicines pipeline on real rows of the source: some medicines in six years. ``live.py`` asks the source."""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
import re
import statistics
import zipfile
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_medicines import pipeline as mod
from openlakehouse_medicines import source
from pyiceberg.catalog.sql import SqlCatalog

with zipfile.ZipFile(Path(__file__).parents[3] / "infra/compose/fixtures/us_medicines.zip") as z:
    FILES = {name: z.read(name) for name in z.namelist()}
GOLD = "lakehouse.gld_medicines"


def lists() -> list[dict[str, str]]:
    """All rows of the files, with the headers of the newest one."""
    out = []
    for name, body in FILES.items():
        if name.endswith(".csv"):
            head, *rows = csv.reader(io.StringIO(body.decode()))
            out += [dict(zip((h.replace("_", " ") for h in head), r, strict=True)) for r in rows]
    return out


ROWS = lists()


def price(medicine: str, day: str) -> float:
    found = [r for r in ROWS if r["NDC Description"] == medicine and r["As of Date"] == day]
    return statistics.median(float(r["NADAC Per Unit"]) for r in found)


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
    """The catalogue and the files, with changes to them."""

    def __init__(self):
        self.files, self.asked = dict(FILES), []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request.url.path.rsplit("/", 1)[-1])
        name = "items.json" if self.asked[-1] == "items" else self.asked[-1]
        return httpx.Response(200, content=self.files[name])

    def newer(self, old: str, new: str, change=lambda body: body) -> None:
        """Another edition of a file, under another name as at the source."""
        self.files["items.json"] = self.files["items.json"].replace(old.encode(), new.encode())
        self.files[new] = change(self.files.pop(old))


def steps(ctx: Ctx, site: Site) -> Ctx:
    ctx.out = [mod.ingest(ctx, httpx.MockTransport(site), wait_s=0), mod.refine(ctx), mod.build_gold(ctx)]
    assert all(ctx.checks.values()), ctx.checks
    return ctx


@pytest.fixture
def run(tmp_path):
    go = lambda: steps(Ctx(go.catalog), go.site)  # noqa: E731
    go.catalog = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    go.site = Site()
    return go


@pytest.fixture(scope="module")
def loaded(tmp_path_factory) -> Ctx:
    """One run for the tests that only read."""
    folder = tmp_path_factory.mktemp("medicines")
    return steps(Ctx(SqlCatalog("t", uri=f"sqlite:///{folder}/c.db", warehouse=f"file://{folder}/wh")), Site())


def test_a_brand_and_its_generic(loaded):
    ((name, kind, unit, usd, generic, times, day, current),) = loaded.rows(
        "SELECT name, kind, unit, price_usd, generic_price_usd, times_generic_price, as_of_date, is_current "
        f"FROM {GOLD}.dim_medicine WHERE medicine = 'LIPITOR 20 MG TABLET'"
    )
    assert (name, kind, unit, day, current) == ("Lipitor", "Brand", "piece", dt.date(2026, 12, 23), True)
    assert usd == pytest.approx(price("LIPITOR 20 MG TABLET", "12/23/2026"))
    assert generic == pytest.approx(price("ATORVASTATIN 20 MG TABLET", "12/23/2026"))
    assert times == pytest.approx(usd / generic, abs=0.1) and times > 500
    assert loaded.rows(
        f"SELECT kind, generic_price_usd FROM {GOLD}.dim_medicine WHERE medicine = 'ATORVASTATIN 20 MG TABLET'"
    ) == [("Generic", None)]


def test_the_generic_of_a_brand_is_found_by_its_price(loaded):
    rows = dict(loaded.rows(f"SELECT medicine, generic FROM {GOLD}.dim_medicine"))
    assert rows["LIPITOR 20 MG TABLET"] == "ATORVASTATIN 20 MG TABLET" and rows["ATORVASTATIN 20 MG TABLET"] is None


def test_what_is_not_in_the_newest_list_does_not_compare_with_today(loaded):
    rows = loaded.rows(
        "SELECT is_current, change_1y_pct IS NULL AND change_5y_pct IS NULL AND times_generic_price IS NULL AS nothing "
        f"FROM {GOLD}.dim_medicine"
    )
    gone = [nothing for current, nothing in rows if not current]
    assert gone and all(gone) and not all(nothing for current, nothing in rows if current)


def test_a_medicine_that_became_cheaper(loaded):
    ((change,),) = loaded.rows(
        f"SELECT change_1y_pct FROM {GOLD}.dim_medicine WHERE medicine = 'DAPAGLIFLOZIN 5 MG TABLET'"
    )
    assert -99 < change < -95
    rows = loaded.rows(
        f"SELECT month, price_usd FROM {GOLD}.fct_medicine_month WHERE medicine = 'DAPAGLIFLOZIN 5 MG TABLET' "
        "AND month >= DATE '2025-12-01' ORDER BY 1"
    )
    assert rows[0][1] > 10 and rows[-1][1] < 0.5


def test_a_change_is_that_of_the_same_packages(loaded):
    """A price jumps when a bottle of another size joins. That is no change of the price."""
    codes = {}
    for r in ROWS:
        if r["As of Date"] in ("12/31/2025", "12/23/2026") and "SODIUM CHLORIDE 0.9% SOL" in r["NDC Description"]:
            codes.setdefault(r["NDC"], {})[r["As of Date"][-4:]] = float(r["NADAC Per Unit"])
    both = [c["2026"] / c["2025"] for c in codes.values() if len(c) == 2]
    ((change,),) = loaded.rows(
        f"SELECT change_1y_pct FROM {GOLD}.dim_medicine WHERE medicine = 'SODIUM CHLORIDE 0.9% SOLUTION'"
    )
    assert change == pytest.approx(100 * (statistics.median(both) - 1), abs=0.1)
    assert loaded.rows(
        f"SELECT count(*) FROM {GOLD}.fct_medicine_month WHERE NOT price_usd BETWEEN lowest_price_usd - 0.00001 "
        "AND highest_price_usd + 0.00001"
    ) == [(0,)]


def test_one_list_for_each_month_and_all_months(loaded):
    rows = loaded.rows(
        f"SELECT month, as_of_date FROM {GOLD}.fct_medicine_month WHERE medicine = 'ELIQUIS 5 MG TABLET' ORDER BY 1"
    )
    assert len(rows) == 72 and rows[-1] == (dt.date(2026, 12, 1), dt.date(2026, 12, 23))
    assert all((day.year, day.month) == (month.year, month.month) for month, day in rows)
    # The files have two lists of December 2026 here, and the last one counts.
    assert {
        r["As of Date"] for r in ROWS if r["As of Date"].startswith("12/") and r["As of Date"].endswith("2026")
    } == {
        "12/16/2026",
        "12/23/2026",
    }


def test_names_of_medicines(loaded):
    names = dict(loaded.rows(f"SELECT medicine, name FROM {GOLD}.dim_medicine"))
    assert names["12HR NASAL DECONGEST ER 120 MG"] == "12hr Nasal Decongest Er 120 Mg"
    assert names["SODIUM CHLORIDE 0.9% SOLUTION"] == "Sodium Chloride"
    assert {n for m, n in names.items() if m.startswith("OZEMPIC")} == {"Ozempic"}
    ((free,),) = loaded.rows(
        f"SELECT over_the_counter FROM {GOLD}.dim_medicine WHERE medicine = 'IBUPROFEN 200 MG TABLET'"
    )
    assert free is True


def test_only_new_files_are_downloaded(run):
    assert run().out[0].message == "new: 2021, 2022, 2023, 2024, 2025, 2026"
    run.site.asked.clear()
    assert run().out[0].message == "no list is new" and run.site.asked == ["items"]
    old = next(n for n in FILES if n.endswith("12-23-2026.csv"))
    run.site.newer(old, old.replace("12-23", "12-30"), lambda b: b.replace(b"12/23/2026", b"12/30/2026"))
    ctx = run()
    assert ctx.out[0].message == "new: 2026"
    assert ctx.rows(f"SELECT max(as_of_date) FROM {GOLD}.dim_medicine") == [(dt.date(2026, 12, 30),)]
    assert ctx.rows("SELECT count(DISTINCT file) FROM lakehouse.brz_medicines.price_lists_raw") == [(6,)]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda b: b.replace(b",EA,", b",CRATE,"), "have a price, unit and kind"),
        (lambda b: b"\n".join(r for r in b.split(b"\n") if b",05/" not in r[-12:]), "is 2 months"),
        (lambda b: b"\n".join(b.split(b"\n")[:40]), "were there before|months"),
    ],
)
def test_a_bad_file_changes_nothing(run, change, message):
    before = run().rows(f"SELECT count(*), sum(price_usd) FROM {GOLD}.fct_medicine_month")
    old = next(n for n in FILES if n.endswith("12-23-2026.csv"))
    run.site.newer(old, old.replace("12-23", "12-30"), change)
    with pytest.raises(DataQualityError, match=message):
        run()
    assert Ctx(run.catalog).rows(f"SELECT count(*), sum(price_usd) FROM {GOLD}.fct_medicine_month") == before


def test_another_format_is_said(run):
    good = run.site.files["items.json"]
    run.site.files["items.json"] = json.dumps([{"title": "State Drug Utilization Data 2025"}]).encode()
    with pytest.raises(source.SourceError, match="no yearly price lists"):
        run()
    run.site.files["items.json"] = b"<html>"
    with pytest.raises(source.SourceError, match="another format"):
        run()
    run.site.files["items.json"] = good
    name = next(n for n in FILES if "2021" in n)
    run.site.files[name] = b"a,b\n1,2\n"
    with pytest.raises(source.SourceError, match="The price lists of 2021 .* have another format"):
        run()
