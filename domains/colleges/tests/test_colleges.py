"""The colleges pipeline on real rows: the colleges of Delaware, the District of Columbia, Rhode Island, Vermont and
Wyoming since 2021 and what they teach, as the source has them. ``live.py`` asks the source."""

from __future__ import annotations

import csv
import datetime as dt
import io
import re
import zipfile
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_colleges import pipeline as mod
from openlakehouse_colleges import source
from openlakehouse_colleges import transforms as sql
from pyiceberg.catalog.sql import SqlCatalog

FIXTURE = Path(__file__).parents[3] / "infra/compose/fixtures/us_colleges.zip"
with zipfile.ZipFile(FIXTURE) as z:
    FILES = {name: z.read(name) for name in z.namelist()}
GOLD, TODAY = "lakehouse.gld_colleges", dt.date(2026, 12, 27)
BROWN, NAME = "217156", "College_Scorecard_Raw_Data_11022026.zip"
CHANGED, LATER = "Mon, 02 Nov 2026 17:12:11 GMT", "Tue, 01 Dec 2026 17:12:11 GMT"


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    def __init__(self, catalog, **params):
        self.catalog, self.params, self.run_id = catalog, {"first_year": 2021} | params, f"r{id(self)}"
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
    """The rows of a file as the source has them, read without the code of the plugin."""
    return list(csv.DictReader(io.StringIO(FILES[name].decode())))


def college(name: str, number: str = BROWN) -> dict[str, str]:
    (row,) = (r for r in table(name) if r["UNITID"] == number)
    return row


class Site:
    """The page and the archive that it links to."""

    def __init__(self):
        self.files, self.changed, self.sent = dict(FILES), CHANGED, 0
        self.href, self.closed = f"https://{source.FILES_HOST}/downloads/{NAME}", False

    def archive(self) -> bytes:
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for name, data in self.files.items():
                z.writestr(name, data)
        return out.getvalue()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/data/":
            if self.closed:
                return httpx.Response(403, text="<H1>403 ERROR</H1>")
            return httpx.Response(200, text=f'<p><a class="x" href="{self.href}" download>All</a></p>')
        if not request.url.path.endswith(NAME):
            return httpx.Response(404)
        self.sent += 1
        return httpx.Response(200, content=self.archive(), headers={"last-modified": self.changed})


@pytest.fixture
def run(tmp_path):
    def go(**params) -> Ctx:
        ctx = Ctx(go.catalog, **params)
        ctx.out = [
            mod.ingest(ctx, httpx.MockTransport(go.site), wait_s=0, today=TODAY),
            mod.refine(ctx),
            mod.build_gold(ctx),
        ]
        assert all(ctx.checks.values()), ctx.checks
        return ctx

    go.catalog = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    go.site = Site()
    return go


def test_the_newest_figures_of_a_college_are_those_of_the_source(run):
    ctx, theirs = run(), college(source.NEWEST)
    assert ctx.rows(
        "SELECT students, admission_pct, tuition_in_state_usd, cost_usd, net_price_usd, price_is_for, pell_pct, "
        "completion_pct, median_debt_usd, earnings_10y_usd, endowment_usd, faculty_salary_usd "
        f"FROM {GOLD}.fct_college WHERE college_id = '{BROWN}'"
    ) == [
        (
            int(theirs["UGDS"]),
            round(100 * float(theirs["ADM_RATE"]), 2),
            int(theirs["TUITIONFEE_IN"]),
            int(theirs["COSTT4_A"]),
            int(theirs["NPT4_PRIV"]),
            "a year",
            round(100 * float(theirs["PCTPELL"]), 2),
            round(100 * float(theirs["C150_4"]), 2),
            int(float(theirs["GRAD_DEBT_MDN"])),
            int(theirs["MD_EARN_WNE_P10"]),
            int(theirs["ENDOWEND"]),
            12 * int(theirs["AVGFACSAL"]),
        )
    ]
    assert ctx.rows(
        "SELECT college, city, state_code, owner, main_degree, highest_degree, place, is_open, first_year, last_year, "
        f"round(latitude, 1) FROM {GOLD}.dim_college WHERE college_id = '{BROWN}'"
    ) == [
        (
            "Brown University",
            "Providence",
            "RI",
            "private, not for profit",
            "bachelor",
            "graduate",
            "city, midsize",
            True,
            2021,
            2025,
            41.8,
        )
    ]


def test_a_figure_is_in_the_school_year_that_it_is_about(run):
    """The source asks for prices after grants, aid and completion when the year is over, and has them a file later."""
    ctx = run()
    same, after = college("MERGED2023_24_PP.csv"), college("MERGED2024_25_PP.csv")
    assert ctx.rows(
        "SELECT students, tuition_in_state_usd, cost_usd, net_price_usd, pell_pct, completion_pct "
        f"FROM {GOLD}.fct_college_year WHERE college_id = '{BROWN}' AND year = 2023"
    ) == [
        (
            int(same["UGDS"]),
            int(same["TUITIONFEE_IN"]),
            int(same["COSTT4_A"]),
            int(after["NPT4_PRIV"]),
            round(100 * float(after["PCTPELL"]), 2),
            round(100 * float(after["C150_4"]), 2),
        )
    ]
    # The newest year has prices before students are counted.
    assert ctx.rows(
        f"SELECT students, net_price_usd, tuition_in_state_usd > 0 FROM {GOLD}.fct_college_year "
        f"WHERE college_id = '{BROWN}' AND year = 2025"
    ) == [(None, None, True)]


def test_what_the_source_hides_or_lacks_is_empty(run):
    ctx = run()
    hidden = sum(r["EARN_MDN_4YR"] == "PS" for r in table(source.PROGRAMS) if r["UNITID"] != "NA")
    ((empty, zero),) = ctx.rows(
        "SELECT count(*) FILTER (earnings_4y_usd IS NULL), count(*) FILTER (earnings_4y_usd = 0) "
        "FROM lakehouse.slv_colleges.program"
    )
    assert empty >= hidden > 1_000 and zero == 0
    open_to_all = {r["UNITID"] for r in table(source.NEWEST) if r["ADM_RATE"] == "NA"}
    ours = {r[0] for r in ctx.rows(f"SELECT college_id FROM {GOLD}.fct_college WHERE admission_pct IS NULL")}
    assert ours and ours <= open_to_all


def test_programs_have_names_places_and_one_figure_for_the_usa(run):
    ctx = run()
    theirs = next(
        r for r in table(source.PROGRAMS) if (r["UNITID"], r["CIPCODE"], r["CREDLEV"]) == (BROWN, "1107", "3")
    )
    assert ctx.rows(
        "SELECT p.program, p.field, f.awards, f.earnings_4y_usd, f.median_debt_usd "
        f"FROM {GOLD}.fct_college_program f JOIN {GOLD}.dim_program p USING (program_code) "
        f"WHERE f.college_id = '{BROWN}' AND f.program_code = '11.07' AND f.degree = 'bachelor'"
    ) == [
        (
            "Computer Science",
            "Computer and information sciences",
            int(theirs["IPEDSCOUNT2"]),
            int(theirs["EARN_MDN_4YR"]),
            None if theirs["DEBT_ALL_STGP_EVAL_MDN"] == "PS" else int(theirs["DEBT_ALL_STGP_EVAL_MDN"]),
        )
    ]
    assert ctx.rows(
        f"SELECT earnings_4y_usd, earnings_4y_low_usd < earnings_4y_usd FROM {GOLD}.fct_usa_program "
        "WHERE program_code = '11.07' AND degree = 'bachelor'"
    ) == [(int(theirs["EARN_MDN_4YR_NAT"]), True)]
    for fact, dim, key in (
        ("fct_college_program", "dim_college", "college_id"),
        ("fct_college_program", "dim_program", "program_code"),
        ("fct_college_year", "dim_college", "college_id"),
        ("fct_college", "dim_college", "college_id"),
    ):
        assert ctx.rows(f"SELECT count(*) FROM {GOLD}.{fact} ANTI JOIN {GOLD}.{dim} USING ({key})") == [(0,)]
    # Colleges abroad have no number and no place in these tables.
    assert any(r["UNITID"] == "NA" for r in table(source.PROGRAMS))
    assert ctx.rows("SELECT count(*) FROM lakehouse.slv_colleges.program WHERE college_id = 'NA'") == [(0,)]


def test_every_field_of_study_has_a_name(run):
    ctx = run()
    codes = {r["CIPCODE"][:2] for r in table(source.PROGRAMS)}
    assert len(codes) > 30 and codes - set(sql.FIELDS) <= {"21", *map(str, range(32, 38)), "53"}
    assert ctx.rows(f"SELECT count(*) FROM {GOLD}.dim_program WHERE program LIKE '%.' OR field IS NULL") == [(0,)]


def test_the_mean_of_a_state_counts_students(run):
    ctx = run()
    theirs = [
        (int(r["UGDS"]), int(r["TUITIONFEE_IN"]))
        for r in table("MERGED2024_25_PP.csv")
        if r["STABBR"] == "VT" and r["CONTROL"] == "1" and r["UGDS"] != "NA" and r["TUITIONFEE_IN"] != "NA"
    ]
    mean = sum(n * fee for n, fee in theirs) / sum(n for n, _ in theirs)
    assert ctx.rows(
        f"SELECT tuition_in_state_usd FROM {GOLD}.fct_state_year "
        "WHERE state_code = 'VT' AND owner = 'public' AND year = 2024"
    ) == [(round(mean),)]
    for one, other in (("fct_state_year", "fct_usa_year"), ("fct_state_year", "fct_college_year")):
        assert ctx.rows(f"SELECT year, sum(students) FROM {GOLD}.{one} GROUP BY 1 ORDER BY 1") == ctx.rows(
            f"SELECT year, sum(students) FROM {GOLD}.{other} WHERE students > 0 GROUP BY 1 ORDER BY 1"
        )
    assert ctx.rows(f"SELECT max(year) FROM {GOLD}.fct_state_year") == [(2024,)]  # 2025 has no students yet


def test_a_college_that_closed_stays_with_its_last_name(run):
    ctx = run()
    gone = {r["UNITID"]: r["INSTNM"] for r in table("MERGED2021_22_PP.csv")}
    for name in FILES:
        if name.startswith("MERGED2025") or name == source.NEWEST:
            gone = {k: v for k, v in gone.items() if k not in {r["UNITID"] for r in table(name)}}
    ours = {
        r[0]: r[1:] for r in ctx.rows(f"SELECT college_id, college, is_open, last_year < 2025 FROM {GOLD}.dim_college")
    }
    assert gone and all(ours[k][1:] == (False, True) and ours[k][0] for k in gone)
    assert ctx.rows(
        f"SELECT count(*) FROM {GOLD}.fct_college JOIN {GOLD}.dim_college USING (college_id) WHERE NOT is_open"
    ) == [(0,)]


def test_an_archive_that_did_not_change_is_not_loaded_again(run):
    first = run()
    assert first.out[0].rows_out == sum(len(table(n)) for n in FILES)
    assert run().out[0].message == "the source has not changed"
    run.site.changed = LATER
    again = run()
    assert again.out[0].rows_out == first.out[0].rows_out
    query = f"SELECT * FROM {GOLD}.fct_college_year ORDER BY 1, 2"
    assert again.rows(query) == first.rows(query)


def test_a_load_that_was_cut_starts_again(run, monkeypatch):
    read = source.read

    def cut(archive, name, columns):
        if name == source.PROGRAMS:
            raise source.SourceError("cut")
        return read(archive, name, columns)

    monkeypatch.setattr(source, "read", cut)
    with pytest.raises(source.SourceError, match="cut"):
        run()
    monkeypatch.setattr(source, "read", read)
    assert run().out[0].rows_out > 0


def test_an_earlier_first_year_loads_again(run):
    run(first_year=2022)
    assert run.site.sent == 1
    ctx = run(first_year=2021)
    assert ctx.rows(f"SELECT min(first_year) FROM {GOLD}.dim_college") == [(2021,)]


@pytest.mark.parametrize(
    ("edit", "says"),
    [
        (lambda f: f.pop("MERGED2023_24_PP.csv"), "lacks a year"),
        (lambda f: f.pop(source.PROGRAMS), "lacks Most-Recent-Cohorts-Field-of-Study"),
        (
            lambda f: f.update({source.NEWEST: f[source.NEWEST].replace(b"NPT4_PUB", b"PRICE", 1)}),
            "another format: it lacks NPT4_PUB",
        ),
    ],
)
def test_an_archive_that_is_not_whole_is_named(run, edit, says):
    edit(run.site.files)
    with pytest.raises(source.SourceError, match=says):
        run()


def test_a_newest_file_that_lost_colleges_stops_the_run_and_gold_stays(run):
    query = f"SELECT * FROM {GOLD}.fct_college ORDER BY 1"
    before = run().rows(query)
    lines = run.site.files[source.NEWEST].splitlines(keepends=True)
    run.site.files[source.NEWEST], run.site.changed = b"".join(lines[:30]), LATER
    with pytest.raises(DataQualityError, match="the newest file has the colleges"):
        run()
    assert Ctx(run.catalog).rows(query) == before


@pytest.mark.parametrize(
    ("href", "says"),
    [
        (f"https://example.org/{NAME}", "another host: example.org"),
        (f"http://{source.FILES_HOST}/downloads/{NAME}", "another host"),
        ("https://example.org/other.zip", "no link"),
    ],
)
def test_only_links_to_the_known_host_are_followed(run, href, says):
    run.site.href = href
    with pytest.raises(source.SourceError, match=says):
        run()
    assert run.site.sent == 0


def test_a_page_that_refuses_this_network_does_not_stop_the_load():
    site, said = Site(), []
    site.closed = True
    with source.client(httpx.MockTransport(site)) as http:
        files = f"https://{source.FILES_HOST}/downloads/"
        assert source.link(http, mod.SOURCE, 0, say=said.append) == files + source.LAST_KNOWN
        # Never back to an older archive than the one that is loaded
        newer = "College_Scorecard_Raw_Data_03012027.zip"
        assert source.link(http, mod.SOURCE, 0, f"{newer} {LATER}", said.append) == files + newer
        assert "403" in said[0] and "there may be a newer one" in said[0] and newer in said[1]
        with pytest.raises(source.SourceError, match="403"):  # A mirror is asked for itself
            source.link(http, "http://mirror.local/data/", 0)


def test_a_mirror_has_the_archive_next_to_its_page():
    site = Site()
    site.href = NAME
    with source.client(httpx.MockTransport(site)) as http:
        assert source.link(http, "http://mirror.local/data/") == f"http://mirror.local/data/{NAME}"


@pytest.mark.parametrize("first", [1995, 2024, 3000])
def test_a_wrong_first_year_is_refused(first):
    with pytest.raises(ValueError, match="first_year"):
        mod.first_year({"first_year": first}, TODAY)
    assert mod.first_year({}, TODAY) == 1996


def test_facts_name_the_college_and_the_subject(run):
    """A question about the best paid degree can be answered from one table: "bachelor" alone is not an answer."""
    ctx = run()
    for fact, names in (
        ("fct_college", ("college",)),
        ("fct_college_program", ("college", "program")),
        ("fct_usa_program", ("program",)),
    ):
        for name in names:
            dim, key = ("dim_college", "college_id") if name == "college" else ("dim_program", "program_code")
            assert ctx.rows(
                f"SELECT count(*) FROM {GOLD}.{fact} f LEFT JOIN {GOLD}.{dim} d USING ({key}) "
                f"WHERE f.{name} IS DISTINCT FROM d.{name}"
            ) == [(0,)]
