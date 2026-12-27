"""The Medicare pipeline on real rows of the editions of 2026: the drugs with the most spending and every sixtieth
other one, the country, all states, and the counties of Delaware, Hawaii, Rhode Island and Puerto Rico. ``live.py`` asks
the source."""

from __future__ import annotations

import csv
import io
import json
import re
import urllib.parse
import zipfile
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_medicare import pipeline as mod
from openlakehouse_medicare.source import SourceError
from pyiceberg.catalog.sql import SqlCatalog

FIXTURE = Path(__file__).parents[3] / "infra/compose/fixtures/us_medicare.zip"
with zipfile.ZipFile(FIXTURE) as z:
    FILES = {name: z.read(name) for name in z.namelist()}
GOLD = "lakehouse.gld_medicare"


def named(word: str) -> str:
    (name,) = [n for n in FILES if word in n]
    return name


PART_D, PART_B, MEDICAID = named("DSD_PTD"), named("DSD_PTB"), named("DSD_MCD")
RECENT, PLACES = named("QDD_PTD"), named("Geographic")


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    def __init__(self, catalog):
        self.catalog, self.params, self.run_id = catalog, {}, f"r{id(self)}"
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


def table(name: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(FILES[name].decode())))


def text(rows: list[dict[str, str]]) -> bytes:
    out = io.StringIO()
    writer = csv.DictWriter(out, list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue().encode()


def total(rows, column, **where) -> float:
    return sum(float(r[column] or 0) for r in rows if all(r[k] == v for k, v in where.items()))


class Site:
    def __init__(self):
        self.files, self.sent = dict(FILES), []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        file = request.url.raw_path.decode().removeprefix("/")
        self.sent.append(file.rsplit("/", 1)[-1])
        return httpx.Response(200, content=self.files[file]) if file in self.files else httpx.Response(404)

    def publish(self, old: str, new: str, body: bytes, title: tuple[str, str] = ("", "")) -> None:
        """The same dataset with another file."""
        self.files[new] = body
        listed = json.loads(self.files["data.json"])
        for entry in listed["dataset"]:
            links = [d for d in entry["distribution"] if (d.get("downloadURL") or "").endswith(old)]
            for link in links:
                link["downloadURL"] = f"https://data.cms.gov/{new}"
                entry["title"] = entry["title"].replace(*title)
        self.files["data.json"] = json.dumps(listed).encode()


@pytest.fixture
def run(tmp_path):
    def go() -> Ctx:
        ctx = Ctx(go.catalog)
        ctx.out = [
            mod.ingest(ctx, httpx.MockTransport(go.site), wait_s=0),
            mod.refine(ctx),
            mod.build_gold(ctx),
        ]
        assert all(ctx.checks.values()), ctx.checks
        return ctx

    go.catalog = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    go.site = Site()
    return go


def test_every_dollar_for_drugs_is_there_once(run):
    ctx = run()
    for program, file in (("Medicare Part D", PART_D), ("Medicaid", MEDICAID), ("Medicare Part B", PART_B)):
        rows = table(file)
        whole = [r for r in rows if r.get("Mftr_Name", "Overall") == "Overall"]
        for year in ("2020", "2024"):
            spent = pytest.approx(total(whole, f"Tot_Spndng_{year}"))
            where = f"WHERE program = '{program}' AND year = {year}"
            assert ctx.rows(f"SELECT sum(spending_usd) FROM {GOLD}.fct_drug_year {where}") == [(spent,)]
            assert ctx.rows(f"SELECT spending_usd FROM {GOLD}.fct_program_year {where}") == [(spent,)]
            if program != "Medicare Part B":
                assert ctx.rows(f"SELECT sum(spending_usd) FROM {GOLD}.fct_drug_maker_year {where}") == [(spent,)]
    recent = [r for r in table(RECENT) if r["Mftr_Name"] == "Overall"]
    assert ctx.rows(
        f"SELECT year, through_quarter, is_whole_year, sum(spending_usd) FROM {GOLD}.fct_drug_recent "
        "GROUP BY ALL ORDER BY 1"
    ) == [
        (2025, 4, True, pytest.approx(total(recent, "Tot_Spndng", Year="2025 (Q1-Q4)"))),
        (2026, 2, False, pytest.approx(total(recent, "Tot_Spndng", Year="2026 (Q1-Q2)"))),
    ]


def test_a_drug_has_one_row_in_every_program(run):
    ctx = run()
    assert ctx.rows(
        f"SELECT drug, generic_name, is_brand, programs, last_year FROM {GOLD}.dim_drug "
        "WHERE drug_id = 'keytruda | pembrolizumab'"
    ) == [("Keytruda", "Pembrolizumab", True, "Medicaid, Medicare Part B, Medicare Part D", 2026)]
    # A star says that a row has several products or forms. It is not a part of the name.
    starred = [r["Brnd_Name"] for r in table(PART_B) if r["Brnd_Name"].endswith("*") and r["Tot_Spndng_2024"]]
    assert starred and ctx.rows(f"SELECT count(*) FROM {GOLD}.dim_drug WHERE drug LIKE '%*%'") == [(0,)]
    assert ctx.rows(
        f"SELECT count(*) FROM {GOLD}.fct_drug_year WHERE is_mixed AND program = 'Medicare Part B' AND year = 2024"
    ) == [(len(starred),)]
    # Rows without a generic name are no medicines, and count neither as brand nor as generic.
    nameless = [r for r in table(PART_B) if not r["Gnrc_Name"]]
    assert nameless and ctx.rows(f"SELECT count(*) FROM {GOLD}.dim_drug WHERE is_brand IS NULL") == [(len(nameless),)]
    generic = [
        r
        for r in table(PART_D)
        if r["Mftr_Name"] == "Overall" and r["Brnd_Name"].strip().lower() == r["Gnrc_Name"].strip().lower()
    ]
    whole = total(table(PART_D), "Tot_Spndng_2024", Mftr_Name="Overall")
    assert generic and ctx.rows(
        f"SELECT generic_spending_pct FROM {GOLD}.fct_program_year WHERE program = 'Medicare Part D' AND year = 2024"
    ) == [(pytest.approx(100 * total(generic, "Tot_Spndng_2024") / whole),)]


def test_prices_follow_the_source(run):
    ctx = run()
    (row,) = [r for r in table(PART_D) if (r["Brnd_Name"], r["Mftr_Name"]) == ("Ozempic", "Overall")]
    ((price, change, person),) = ctx.rows(
        f"SELECT unit_price_usd, unit_price_change_pct, per_person_usd FROM {GOLD}.fct_drug_year "
        "WHERE drug_id = 'ozempic | semaglutide' AND year = 2024 AND program = 'Medicare Part D'"
    )
    assert price == float(row["Avg_Spnd_Per_Dsg_Unt_Wghtd_2024"])
    assert change == pytest.approx(100 * float(row["Chg_Avg_Spnd_Per_Dsg_Unt_23_24"]), abs=1e-4)
    assert person == pytest.approx(float(row["Avg_Spnd_Per_Bene_2024"]), rel=1e-6)
    # Nobody sold it before: no row, and no change in its first year.
    late = [r for r in table(PART_D) if r["Mftr_Name"] == "Overall" and not r["Tot_Spndng_2020"]]
    assert late and ctx.rows(
        f"SELECT count(*) FROM {GOLD}.fct_drug_year WHERE program = 'Medicare Part D' AND year = 2020"
    ) == [(sum(1 for r in table(PART_D) if r["Mftr_Name"] == "Overall") - len(late),)]
    assert ctx.rows(f"SELECT count(unit_price_change_pct) FROM {GOLD}.fct_drug_year WHERE year = 2020") == [(0,)]


def test_people_and_payments_of_a_place(run):
    ctx = run()
    (us,) = [
        r for r in table(PLACES) if (r["YEAR"], r["BENE_GEO_LVL"], r["BENE_AGE_LVL"]) == ("2024", "National", "All")
    ]
    ((people, private, paid, person),) = ctx.rows(
        f"SELECT people, private_plan_pct, payments_usd, per_person_usd FROM {GOLD}.fct_year "
        "WHERE year = 2024 AND age_group = 'All'"
    )
    assert (people, paid) == (int(us["BENES_TOTAL_CNT"]), float(us["TOT_MDCR_PYMT_AMT"]))
    assert private == pytest.approx(54.84, abs=0.01)  # the source: MA_PRTCPTN_RATE 0.5484
    assert person == pytest.approx(13605.51, abs=0.01)  # the source: TOT_MDCR_PYMT_PC
    assert ctx.rows(
        f"SELECT county, state_code FROM {GOLD}.fct_county_year WHERE county_code = '10003' AND year = 2024"
    ) == [("New Castle", "DE")]
    # Rows for people whose county or state is unknown are set aside.
    reasons = {r for (r,) in ctx.rows("SELECT DISTINCT reason FROM lakehouse.slv_medicare.rejects")}
    assert reasons == {"no single state", "county unknown"}
    assert ctx.rows(f"SELECT count(DISTINCT state_code) FROM {GOLD}.fct_state_year") == [(53,)]
    # Few people: the source says nothing, and so do we.
    rows = [r for r in table(PLACES) if r["BENE_GEO_CD"] == "15005"]
    known = [r for r in rows if r["BENES_TOTAL_CNT"] != "*"]
    assert len(known) < len(rows)
    assert ctx.rows(f"SELECT count(*) FROM {GOLD}.fct_county_year WHERE county_code = '15005'") == [(len(known),)]


def test_kinds_of_care_add_up(run):
    ctx = run()
    (us,) = [
        r for r in table(PLACES) if (r["YEAR"], r["BENE_GEO_LVL"], r["BENE_AGE_LVL"]) == ("2024", "National", "All")
    ]
    ((kinds, paid),) = ctx.rows(f"SELECT count(*), sum(payments_usd) FROM {GOLD}.fct_service_year WHERE year = 2024")
    assert kinds == 18
    assert paid == pytest.approx(float(us["TOT_MDCR_PYMT_AMT"]), rel=1e-9)
    ((pct,),) = ctx.rows(
        f"SELECT people_with_it_pct FROM {GOLD}.fct_service_year WHERE year = 2024 AND service = 'hospice'"
    )
    assert pct == pytest.approx(3.04, abs=0.01)


def test_a_new_edition_adds_a_year_and_keeps_the_oldest(run):
    had = run().rows(f"SELECT * FROM {GOLD}.fct_drug_year ORDER BY ALL")
    run.site.sent.clear()
    again = run()
    assert run.site.sent == ["data.json"] and again.out[0].rows_out == 0
    assert again.rows(f"SELECT * FROM {GOLD}.fct_drug_year ORDER BY ALL") == had

    # Next year's file has 2021 to 2025. The year 2020 comes from the edition before.
    def shifted(row):
        out = {re.sub(r"_(20\d\d)$", lambda m: f"_{int(m[1]) + 1}", k): v for k, v in row.items()}
        return {k: (str(2 * float(v)) if k.startswith("Tot_Spndng_") and v else v) for k, v in out.items()}

    run.site.publish(PART_D, "next/DSD_PTD.csv", text([shifted(r) for r in table(PART_D)]), ("2024-", "2025-"))
    ctx = run()
    assert run.site.sent[-1] == "DSD_PTD.csv"
    years = dict(ctx.rows(f"SELECT year, spending_usd FROM {GOLD}.fct_program_year WHERE program = 'Medicare Part D'"))
    old = {y: total(table(PART_D), f"Tot_Spndng_{y}", Mftr_Name="Overall") for y in range(2020, 2025)}
    assert years[2020] == pytest.approx(old[2020])
    assert {y: years[y] for y in range(2021, 2026)} == {y: pytest.approx(2 * old[y - 1]) for y in range(2021, 2026)}


def test_a_corrected_file_replaces_the_edition(run):
    count = "SELECT count(*) FROM lakehouse.brz_medicare.drugs_raw"
    had = run().rows(count)
    run.site.publish(RECENT, "fixed/QDD_PTD.csv", FILES[RECENT])
    assert run().rows(count) == had


def test_figures_that_do_not_add_up_leave_gold_alone(run):
    had = run().rows(f"SELECT * FROM {GOLD}.fct_drug_year ORDER BY ALL")
    rows = [r for r in table(PART_D) if r["Mftr_Name"] != "Novo Nordisk"]
    run.site.publish(PART_D, "bad/DSD_PTD.csv", text(rows))
    with pytest.raises(DataQualityError, match="makers add up to the drug"):
        run()
    run.site.publish("bad/DSD_PTD.csv", PART_D, FILES[PART_D])
    rows = [r for r in table(PLACES) if r["BENE_GEO_DESC"] != "FL"]
    run.site.publish(PLACES, "bad/places.csv", text(rows))
    with pytest.raises(DataQualityError, match="states add up to the country"):
        run()
    rows = [r | {"IP_MDCR_PYMT_AMT": "0"} for r in table(PLACES)]
    run.site.publish("bad/places.csv", "bad/care.csv", text(rows))
    with pytest.raises(DataQualityError, match="kinds of care add up to the whole"):
        run()
    rows = [r | {"Tot_Spndng_2024": "a lot"} for r in table(MEDICAID)]
    run.site.publish("bad/care.csv", PLACES, FILES[PLACES])
    run.site.publish(MEDICAID, "bad/DSD_MCD.csv", text(rows))
    with pytest.raises(DataQualityError, match="rows broke a rule"):
        run()
    assert Ctx(run.catalog).rows(f"SELECT * FROM {GOLD}.fct_drug_year ORDER BY ALL") == had


def test_a_missing_or_strange_file_stops_the_run(run):
    run.site.files["data.json"] = FILES["data.json"].replace(b"Medicaid Spending by Drug :", b"Medicaid Drugs :")
    with pytest.raises(SourceError, match="has no file for: Medicaid Spending by Drug"):
        run()
    run.site.files["data.json"] = b"<html>Sorry</html>"
    with pytest.raises(SourceError, match="another format"):
        run()
    run.site.files["data.json"] = FILES["data.json"]
    run.site.files[PART_D] = b"a,b\n1,2\n"
    with pytest.raises(SourceError, match="DSD_PTD.* has another format"):
        run()
    del run.site.files[PART_D]
    with pytest.raises(SourceError, match="DSD_PTD.* HTTP 404"):
        run()


def test_texts_of_others_are_not_stored(run):
    """What a drug is used for was written by a company, and codes of procedures belong to a medical association."""
    ctx = run()
    for ident in (mod.DRUGS_RAW, mod.DRUGS, *mod.GOLD):
        names = " ".join(f.name for f in ctx.catalog.load_table(ident).schema().fields).lower()
        assert "uses" not in names and "hcpcs" not in names, ident
    assert not any(r["Drug_Uses"] for r in table(RECENT))
    assert not any(r["HCPCS_Cd"] or r["HCPCS_Desc"] for r in table(PART_B))


def test_every_table_names_its_source():
    assert all("Centers for Medicare & Medicaid Services" in comment for _, comment, _, _ in mod.GOLD.values())
    assert urllib.parse.urlsplit(mod.SOURCE).hostname == "data.cms.gov"
