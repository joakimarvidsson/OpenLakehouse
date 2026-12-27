"""The loans pipeline on real loans: those of the US islands, and the 504 loans of Vermont and Delaware, as of 30
September 2026. The columns about the borrower are empty, everything else is unchanged. ``live.py`` asks the source."""

from __future__ import annotations

import collections
import csv
import datetime as dt
import io
import json
import re
import zipfile
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_loans import pipeline as mod
from openlakehouse_loans.source import COLUMNS, SourceError
from pyiceberg.catalog.sql import SqlCatalog

FIXTURE = Path(__file__).parents[3] / "infra/compose/fixtures/us_business_loans.zip"
with zipfile.ZipFile(FIXTURE) as z:
    FILES = {name: z.read(name) for name in z.namelist()}
PATH = "sites/default/files/uploaded_resources/FOIA_{}_asof_{}.csv"
NEWEST = PATH.format("7a_FY2020_Present", "260930")
GOLD = "lakehouse.gld_loans"
FAILED, REPAID = {"CHGOFF"}, {"PIF", "P I F"}
NEVER_PAID_OUT = {"CANCLD", "COMMIT", "NOT FUNDED"}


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


def table(body: bytes) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(body.decode())))


def text(rows: list[dict[str, str]]) -> bytes:
    out = io.StringIO()
    writer = csv.DictWriter(out, list(rows[0]), quoting=csv.QUOTE_ALL)
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue().encode()


# Every loan with an amount, read without the code under test.
LOANS = [
    {k: v.strip() for k, v in r.items()}
    for name, body in FILES.items()
    if name.endswith(".csv")
    for r in table(body)
    if float(r["GrossApproval"]) > 0
]


class Site:
    def __init__(self):
        self.files, self.sent = dict(FILES), []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        file = request.url.path.removeprefix("/")
        self.sent.append(file.rsplit("/", 1)[-1])
        return httpx.Response(200, content=self.files[file]) if file in self.files else httpx.Response(404)

    def rename(self, old: str, new: str) -> None:
        self.files[new] = self.files.pop(old)
        self.files["data.json"] = self.files["data.json"].replace(old.encode(), new.encode())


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


def test_every_loan_is_there_with_its_outcome(run):
    ctx = run()
    assert len(LOANS) > 2400
    assert ctx.rows("SELECT reason, count(*) FROM lakehouse.slv_loans.rejects GROUP BY 1") == [("no amount", 2)]
    for program, theirs in (("7a", "7A"), ("504", "504")):
        loans = [r for r in LOANS if r["Program"] == theirs]
        out = [r for r in loans if r["LoanStatus"] not in NEVER_PAID_OUT]
        failed = [r for r in out if r["LoanStatus"] in FAILED]
        assert failed and ctx.rows(
            "SELECT sum(loans)::INT, sum(paid_out)::INT, sum(paid_in_full)::INT, sum(charged_off)::INT, "
            "sum(amount_usd::DECIMAL(38, 2))::DOUBLE, sum(charged_off_usd::DECIMAL(38, 2))::DOUBLE "
            f"FROM {GOLD}.fct_year WHERE program = '{program}'"
        ) == [
            (
                len(loans),
                len(out),
                sum(r["LoanStatus"] in REPAID for r in out),
                len(failed),
                pytest.approx(sum(float(r["GrossApproval"]) for r in loans)),
                pytest.approx(sum(float(r["GrossChargeOffAmount"]) for r in loans)),
            )
        ]


def test_the_borrower_is_nowhere(run):
    """The files of the SBA have the name and the address. No table has a column for them."""
    assert {"BorrName", "BorrStreet", "BorrCity", "BorrState", "BorrZip"} <= set(table(FILES[NEWEST])[0])
    assert not [theirs for pair in COLUMNS.values() for theirs in pair if theirs and theirs.startswith("Borr")]
    row = table(FILES[NEWEST])[0] | {"BorrName": "JANE EXAMPLE", "BorrStreet": "1 Secret Street"}
    run.site.files[NEWEST] = text([row, *table(FILES[NEWEST])[1:]])
    ctx = run()
    for ident in (mod.BRONZE, mod.SILVER, mod.LOAN):
        assert "EXAMPLE" not in str(ctx.sql(f"SELECT * FROM lakehouse.{ident}").to_pylist()).upper()


def test_a_share_means_the_same_in_every_fact(run):
    ctx = run()
    for fact, column in (
        ("fct_state_year", "ProjectState"),
        ("fct_industry_year", "NaicsCode"),
        ("fct_lender_year", "LocationID"),
        ("fct_franchise", "FranchiseCode"),
    ):
        known = [r for r in LOANS if r[column]]
        assert ctx.rows(f"SELECT sum(loans)::INT, sum(charged_off)::INT FROM {GOLD}.{fact}") == [
            (len(known), sum(r["LoanStatus"] in FAILED for r in known))
        ], fact
        assert ctx.rows(
            f"SELECT count(*) FROM {GOLD}.{fact} WHERE paid_out > 0 "
            "AND charged_off_pct IS DISTINCT FROM round(100.0 * charged_off / paid_out, 2)"
        ) == [(0,)], fact


def test_years_are_compared_at_the_same_age(run):
    ctx = run()
    paid_out = failed = 0
    for r in LOANS:
        if r["Program"] == "7A" and r["ApprovalFY"] == "2007" and r["LoanStatus"] not in NEVER_PAID_OUT:
            paid_out += 1
            start = dt.date.fromisoformat(r["ApprovalDate"])
            end = r["ChargeOffDate"]
            failed += bool(end) and dt.date.fromisoformat(end) < start.replace(year=start.year + 5)
    assert failed and ctx.rows(
        f"SELECT paid_out, charged_off::INT FROM {GOLD}.fct_age "
        "WHERE program = '7a' AND fiscal_year = 2007 AND years_after_approval = 5"
    ) == [(paid_out, failed)]
    # The loans of fiscal year 2023 were three years old on 30 September 2026, and not all of them four.
    assert ctx.rows(
        f"SELECT max(years_after_approval) FROM {GOLD}.fct_age WHERE program = '7a' AND fiscal_year = 2023"
    ) == [(3,)]
    assert ctx.rows(f"SELECT max(fiscal_year) FROM {GOLD}.fct_age") == [(2025,)]


def test_lenders_and_industries_have_names(run):
    ctx = run()
    kinds = {k for (k,) in ctx.rows(f"SELECT DISTINCT kind FROM {GOLD}.dim_lender")}
    assert {"bank", "certified development company"} <= kinds
    ((lender, bank),) = ctx.rows(
        f"SELECT lender_name, bank_id FROM {GOLD}.dim_lender WHERE lender_name = 'Bank of Guam'"
    )
    (certificate,) = {r["BankFDICNumber"] for r in LOANS if r.get("BankName") == lender}
    assert bank == int(certificate)
    assert ctx.rows(f"SELECT industry, sector FROM {GOLD}.dim_industry WHERE industry_code = '722511'") == [
        ("Full-Service Restaurants", "Hotels and restaurants")
    ]
    for key, dim in (("lender_id", "dim_lender"), ("industry_code", "dim_industry")):
        assert ctx.rows(
            f"SELECT count(*) FROM {GOLD}.fct_loan ANTI JOIN {GOLD}.{dim} USING ({key}) WHERE {key} IS NOT NULL"
        ) == [(0,)]


def test_only_a_new_edition_is_downloaded(run):
    loans = f"SELECT * FROM {GOLD}.fct_loan ORDER BY ALL"
    had = run().rows(loans)
    run.site.sent.clear()
    again = run()
    assert run.site.sent == ["data.json"] and again.out[0].rows_out == 0 and again.rows(loans) == had

    newer = PATH.format("7a_FY2020_Present", "261231")
    rows = [r | {"AsOfDate": "2026-12-31"} for r in table(FILES[NEWEST])]
    alive = next(r for r in rows if r["LoanStatus"] == "EXEMPT")
    alive |= {"LoanStatus": "CHGOFF", "ChargeOffDate": "2026-12-01", "GrossChargeOffAmount": "1000.0"}
    run.site.rename(NEWEST, newer)
    run.site.files[newer] = text(rows)
    run.site.sent.clear()
    after = run()
    assert run.site.sent == ["data.json", newer.rsplit("/", 1)[-1]]
    failed = f"SELECT count(*) FROM {GOLD}.fct_loan WHERE is_charged_off"
    assert len(after.rows(loans)) == len(had)
    assert after.rows(failed) == [(sum(r["LoanStatus"] in FAILED for r in LOANS) + 1,)]


def test_files_that_are_cut_in_another_way_replace_the_old_ones(run):
    """In 2030 the SBA will begin a new file. The loans in it must not be there twice."""
    count = f"SELECT count(*) FROM {GOLD}.fct_loan"
    had = run().rows(count)
    rows = table(FILES[NEWEST])
    listed = json.loads(FILES["data.json"])
    links = [d for x in listed["dataset"] for d in x["distribution"] if d.get("downloadURL", "").endswith(NEWEST)]
    first, second = (PATH.format(f"7a_{years}", "261231") for years in ("FY2020_FY2024", "FY2025_Present"))
    links[0]["downloadURL"] = f"https://data.sba.gov/{first}"
    listed["dataset"][0]["distribution"].append({"downloadURL": f"https://data.sba.gov/{second}"})
    run.site.files["data.json"] = json.dumps(listed).encode()
    for file, new in ((first, False), (second, True)):
        part = [r | {"AsOfDate": "2026-12-31"} for r in rows if (int(r["ApprovalFY"]) >= 2025) == new]
        run.site.files[file] = text(part)
    ctx = run()
    assert ctx.rows(count) == had
    assert {p for (p,) in ctx.rows("SELECT DISTINCT part FROM lakehouse.brz_loans.loans_raw")} >= {"7a 2020", "7a 2025"}


def test_a_missing_file_stops_the_run(run):
    run.site.files["data.json"] = FILES["data.json"].replace(b"FOIA_7a_FY2000_FY2009", b"Loans_of_ten_years")
    with pytest.raises(SourceError, match="no 7a file for the fiscal years from 2000"):
        run()
    run.site.files["data.json"] = b"<html>Sorry</html>"
    with pytest.raises(SourceError, match="another format"):
        run()
    run.site.files["data.json"] = FILES["data.json"]
    del run.site.files[NEWEST]
    with pytest.raises(SourceError, match="FOIA_7a_FY2020_Present_asof_260930.csv .* HTTP 404"):
        run()


def test_bad_files_leave_gold_alone(run):
    had = run().rows(f"SELECT * FROM {GOLD}.fct_loan ORDER BY ALL")
    newer = PATH.format("7a_FY2020_Present", "261231")
    run.site.rename(NEWEST, newer)
    with pytest.raises(DataQualityError, match="should have the edition of 2026-12-31"):
        run()
    fresh = [r | {"AsOfDate": "2026-12-31"} for r in table(FILES[NEWEST])]
    run.site.files[newer] = text([{k: v for k, v in r.items() if k != "LoanStatus"} for r in fresh])
    with pytest.raises(SourceError, match="another format"):
        run()
    run.site.files[newer] = text([r | {"LoanStatus": "SOMETHING NEW"} for r in fresh])
    with pytest.raises(DataQualityError, match="of the file 7a 2020 broke a rule"):
        run()
    assert Ctx(run.catalog).rows(f"SELECT * FROM {GOLD}.fct_loan ORDER BY ALL") == had
    silver = collections.Counter(Ctx(run.catalog).rows("SELECT part FROM lakehouse.slv_loans.loans"))
    assert sum(silver.values()) == len(LOANS)


def test_every_table_names_its_source():
    assert all("US Small Business Administration" in comment for _, comment in mod.GOLD.values())
