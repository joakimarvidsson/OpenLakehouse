"""The elections pipeline on real rows of three cycles: all candidates of Ohio, Montana and Delaware, the best known
ones for President, made-up ones, and all payments of four super PACs. ``live.py`` asks the source."""

from __future__ import annotations

import datetime as dt
import hashlib
import io
import re
import zipfile
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_elections import pipeline as mod
from openlakehouse_elections.source import KINDS, SourceError
from pyiceberg.catalog.sql import SqlCatalog

FIXTURE = Path(__file__).parents[3] / "infra/compose/fixtures/us_elections.zip"
with zipfile.ZipFile(FIXTURE) as z:
    FILES = {name: z.read(name) for name in z.namelist()}
GOLD, TODAY = "lakehouse.gld_elections", dt.date(2026, 12, 27)


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    def __init__(self, catalog, **params):
        self.catalog, self.params, self.run_id = catalog, {"first_cycle": 2022} | params, f"r{id(self)}"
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


def table(kind: str, cycle: int) -> list[dict[str, str]]:
    body = FILES[KINDS[kind].path.format(cycle=cycle, yy=cycle % 100)]
    with zipfile.ZipFile(io.BytesIO(body)) as z:
        lines = z.read(z.namelist()[0]).decode().splitlines()
    return [dict(zip(KINDS[kind].columns.split(), line.split("|"), strict=True)) for line in lines]


def total(rows, column, **where) -> float:
    return sum(float(r[column] or 0) for r in rows if all(r[k] == v for k, v in where.items()))


class Site:
    def __init__(self):
        self.files, self.sent = dict(FILES), []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        file = request.url.path.removeprefix("/files/bulk-downloads/")
        if file not in self.files:
            return httpx.Response(404)
        tag = f'"{hashlib.md5(self.files[file], usedforsecurity=False).hexdigest()}"'
        if request.headers.get("if-none-match") == tag:
            return httpx.Response(304)
        self.sent.append(file)
        return httpx.Response(200, content=self.files[file], headers={"etag": tag})

    def write(self, kind: str, cycle: int, rows: list[dict[str, str]], encoding: str = "utf-8") -> None:
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as z:
            z.writestr("file.txt", "".join("|".join(r.values()) + "\n" for r in rows).encode(encoding))
        self.files[KINDS[kind].path.format(cycle=cycle, yy=cycle % 100)] = out.getvalue()


@pytest.fixture
def run(tmp_path):
    def go(today: dt.date = TODAY) -> Ctx:
        ctx = Ctx(go.catalog)
        ctx.out = [
            mod.ingest(ctx, httpx.MockTransport(go.site), wait_s=0, today=today),
            mod.refine(ctx),
            mod.build_gold(ctx),
        ]
        assert all(ctx.checks.values()), ctx.checks
        return ctx

    go.catalog = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    go.site = Site()
    return go


def test_a_candidate_has_the_figures_of_the_source(run):
    ctx = run()
    (moreno,) = [r for r in table("candidate_money", 2024) if r["cand_name"].startswith("MORENO, BERN")]
    paid = table("support", 2024)
    ((raised, spent, against, standing, running, main),) = ctx.rows(
        "SELECT receipts_usd, spending_usd, outside_against_usd, standing, is_running, is_main "
        f"FROM {GOLD}.fct_candidate_cycle WHERE candidate_id = '{moreno['cand_id']}' AND cycle = 2024"
    )
    assert (raised, spent) == (float(moreno["ttl_receipts"]), float(moreno["ttl_disb"]))
    wanted = total(paid, "transaction_amt", cand_id=moreno["cand_id"], transaction_tp="24A", memo_cd="")
    assert against == pytest.approx(wanted) and wanted > 1e6
    assert (standing, running, main) == ("challenger", True, True)
    assert ctx.rows(
        f"SELECT party, office, state_code FROM {GOLD}.dim_candidate WHERE candidate_id = '{moreno['cand_id']}'"
    ) == [("Republican Party", "Senate", "OH")]


def test_a_campaign_with_two_ids_counts_once(run):
    ctx = run()
    rows = ctx.rows(
        f"SELECT candidate_id, receipts_usd, is_main FROM {GOLD}.fct_candidate_cycle "
        "WHERE candidate_id IN ('P80000722', 'P00009423') AND cycle = 2024 ORDER BY is_main"
    )
    assert [r[2] for r in rows] == [False, True] and rows[0][1] == rows[1][1] > 1e9
    ((raised,),) = ctx.rows(
        f"SELECT receipts_usd FROM {GOLD}.fct_party_cycle "
        "WHERE cycle = 2024 AND office = 'President' AND party_group = 'Democratic'"
    )
    others = total(table("candidate_money", 2024), "ttl_receipts", cand_pty_affiliation="DEM")
    assert rows[0][1] <= raised < others  # Biden and Harris are one campaign


def test_a_campaign_that_became_a_pac_is_not_lost(run):
    ctx = run()
    (own,) = [r for r in table("committee_money", 2024) if r["cmte_id"] == "C00828541"]
    (summary,) = [r for r in table("candidate_money", 2024) if r["cand_id"] == "P80001571"]
    assert float(summary["ttl_receipts"]) < 1e6
    assert ctx.rows(
        f"SELECT receipts_usd, basis, is_main FROM {GOLD}.fct_candidate_cycle "
        "WHERE candidate_id = 'P80001571' AND cycle = 2024"
    ) == [(float(own["ttl_receipts"]), "own committee", True)]


def test_made_up_filings_are_marked_and_not_counted(run):
    ctx = run()
    made_up = ctx.rows(
        f"SELECT candidate_id, receipts_usd, is_main FROM {GOLD}.fct_candidate_cycle WHERE is_made_up AND cycle = 2022 "
        "ORDER BY 2 DESC"
    )
    assert made_up[0] == ("P40004541", 384e6, False) and not any(r[2] for r in made_up)
    ((most,),) = ctx.rows(
        f"SELECT coalesce(max(receipts_usd), 0) FROM {GOLD}.fct_race_cycle WHERE cycle = 2022 AND office = 'President'"
    )
    assert most < 1e6


def test_a_race_is_the_sum_of_its_candidates(run):
    ctx = run()
    ((over, candidates, spent, outside, whole),) = ctx.rows(
        "SELECT is_over, candidates, spending_usd, outside_for_usd + outside_against_usd, total_usd "
        f"FROM {GOLD}.fct_race_cycle WHERE race = 'Senate OH' AND cycle = 2024"
    )
    ran = {
        r["cand_id"] for r in table("candidates", 2024) if r["cand_election_yr"] == "2024" and r["cand_status"] == "C"
    }
    rows = [r for r in table("candidate_money", 2024) if r["cand_id"] in ran and r["cand_id"].startswith("S")]
    rows = [r for r in rows if r["cand_office_st"] in ("", "OH")]
    names = {r["cand_id"]: r["cand_office_st"] for r in table("candidates", 2024)}
    rows = [r for r in rows if names[r["cand_id"]] == "OH"]
    assert over and candidates == len(rows) >= 4
    assert spent == pytest.approx(total(rows, "ttl_disb")) and whole == pytest.approx(spent + outside)


def test_a_cycle_is_the_sum_of_everything_that_counts(run):
    ctx = run()
    ((raised, house, outside, over),) = ctx.rows(
        f"SELECT receipts_usd, house_receipts_usd, outside_usd, is_over FROM {GOLD}.fct_cycle WHERE cycle = 2024"
    )
    main = f"FROM {GOLD}.fct_candidate_cycle WHERE is_main AND cycle = 2024"
    assert ctx.rows(f"SELECT sum(receipts_usd), sum(receipts_usd) FILTER (office = 'House') {main}") == [
        (pytest.approx(raised), pytest.approx(house))
    ]
    assert outside == pytest.approx(total(table("committee_money", 2024), "ind_exp")) and over


def test_outside_spending_of_a_super_pac_is_that_of_its_summary(run):
    ctx = run()
    ((paid, summary, kind),) = ctx.rows(
        f"SELECT sum(s.amount_usd), max(c.outside_usd), max(d.kind) FROM {GOLD}.fct_support_cycle s "
        f"JOIN {GOLD}.fct_committee_cycle c USING (committee_id, cycle) JOIN {GOLD}.dim_committee d "
        "USING (committee_id) WHERE cycle = 2024 AND committee_id = 'C00865444' AND s.kind LIKE 'spent %'"
    )
    assert paid == pytest.approx(summary, rel=0.05) and kind == "super PAC"
    ((dated, undated),) = ctx.rows(
        f"SELECT (SELECT sum(for_usd + against_usd) FROM {GOLD}.fct_outside_month), "
        "(SELECT sum(amount_usd) FROM lakehouse.slv_elections.support WHERE kind LIKE 'spent %' AND day IS NULL)"
    )
    ((every,),) = ctx.rows(f"SELECT sum(amount_usd) FROM {GOLD}.fct_support_cycle WHERE kind LIKE 'spent %'")
    assert dated + (undated or 0) == pytest.approx(every)


def test_no_payment_is_lost_without_a_reason(run):
    ctx = run()
    ((kept, left),) = ctx.rows(
        "SELECT (SELECT sum(payments) FROM lakehouse.slv_elections.support), "
        "(SELECT sum(payments) FROM lakehouse.slv_elections.rejects)"
    )
    assert int(kept) + int(left) == sum(len(table("support", c)) for c in (2022, 2024, 2026))
    reasons = {r for (r,) in ctx.rows("SELECT DISTINCT reason FROM lakehouse.slv_elections.rejects")}
    assert reasons >= {"counted in another row", "no candidate named"}


def test_addresses_and_employers_are_not_stored(run):
    ctx = run()
    for ident in (*mod.RAW.values(), *mod.SILVER, *mod.GOLD):
        names = {f.name for f in ctx.catalog.load_table(ident).schema().fields}
        assert not names & {"tres_nm", "employer", "occupation", "name", "city", "zip_code", "cand_st1", "cmte_st1"}, (
            ident
        )


def test_only_changed_files_are_loaded_again(run):
    run()
    run.site.sent.clear()
    assert run().out[0].message == "no file has changed" and run.site.sent == []
    rows = table("candidate_money", 2026)
    rows[0]["ttl_receipts"] = "123456789"
    run.site.write("candidate_money", 2026, rows)
    ctx = run()
    assert run.site.sent == ["2026/weball26.zip"]
    assert ctx.rows(
        f"SELECT receipts_usd FROM {GOLD}.fct_candidate_cycle WHERE cycle = 2026 "
        f"AND candidate_id = '{rows[0]['cand_id']}'"
    ) == [(123456789.0,)]


def test_a_new_cycle_may_have_no_files_yet_and_is_not_over(run):
    run(dt.date(2027, 1, 4))  # asks for 2028 too
    for kind in ("candidate_money", "committee_money"):
        run.site.write(kind, 2026, [r | {"cvg_end_dt": "09/30/2026"} for r in table(kind, 2026)])
    ctx = run()
    assert ctx.rows(f"SELECT DISTINCT cycle, is_over FROM {GOLD}.fct_party_cycle ORDER BY 1") == [
        (2022, True),
        (2024, True),
        (2026, False),
    ]


def test_an_older_file_that_is_missing_is_an_error(run):
    del run.site.files["2024/pas224.zip"]
    with pytest.raises(SourceError, match=r"2024/pas224.zip of the Federal Election Commission.*404"):
        run()


def test_names_in_both_kinds_of_text(run):
    rows = table("candidates", 2026)
    rows[0]["cand_name"], rows[1]["cand_name"] = "CASTRO, JULIÁN", "MUÑOZ, ANA"
    nameless = rows[2]["cand_id"]
    for cycle in (2022, 2024, 2026):  # some registered without a name
        for kind in ("candidates", "candidate_money"):
            listed = rows if (kind, cycle) == ("candidates", 2026) else table(kind, cycle)
            run.site.write(kind, cycle, [r | ({"cand_name": ""} if r["cand_id"] == nameless else {}) for r in listed])
    rows[2]["cand_name"] = ""
    out = io.BytesIO()
    lines = [("|".join(r.values()) + "\n").encode("latin-1" if i == 1 else "utf-8") for i, r in enumerate(rows)]
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("cn.txt", b"".join(lines))
    run.site.files["2026/cn26.zip"] = out.getvalue()
    ctx = run()
    found = {n for (n,) in ctx.rows("SELECT candidate FROM lakehouse.slv_elections.candidates WHERE cycle = 2026")}
    assert found >= {"CASTRO, JULIÁN", "MUÑOZ, ANA", nameless}


def test_another_format_is_said(run):
    run.site.write("support", 2024, [{"a": "1", "b": "2"}])
    with pytest.raises(SourceError, match="has another format"):
        run()


def test_a_made_up_campaign_that_is_not_on_the_list_stops_the_run(run):
    run()
    before = run.catalog.load_table("gld_elections.fct_candidate_cycle").current_snapshot().snapshot_id
    rows = table("candidate_money", 2026)
    rows[0]["ttl_receipts"] = "4824617973"
    run.site.write("candidate_money", 2026, rows)
    with pytest.raises(DataQualityError, match="no campaign is larger than any before"):
        run()
    assert run.catalog.load_table("gld_elections.fct_candidate_cycle").current_snapshot().snapshot_id == before


@pytest.mark.parametrize("first", [2009, 2006, 2100, "x"])
def test_a_wrong_first_cycle_is_refused(first):
    with pytest.raises(ValueError):
        mod.pipeline.validate({"first_cycle": first})
