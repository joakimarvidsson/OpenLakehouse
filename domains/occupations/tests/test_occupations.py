"""The occupations pipeline on 50 real occupations of O*NET 31.1 and of the Anthropic Economic Index of December 2026.
``live.py`` asks the sources."""

from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse.pipelines.download import SourceError
from openlakehouse_occupations import pipeline as mod
from openlakehouse_occupations.names import GROUPS
from pyiceberg.catalog.sql import SqlCatalog

with zipfile.ZipFile(Path(__file__).parents[3] / "infra/compose/fixtures/occupations.zip") as z:
    FILES = {"/" + name.removeprefix("occupations/"): z.read(name) for name in z.namelist()}
ONET = "/dl_files/database/db_31_1_csv.zip"
TREE = "/api/datasets/Anthropic/EconomicIndex/tree/main/labor_market_impacts"
LATEST = "/datasets/Anthropic/EconomicIndex/resolve/main/labor_market_impacts/2026_12/"
GOLD = "lakehouse.gld_occupations"


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    def __init__(self, catalog, **params):
        self.catalog, self.params, self.run_id = catalog, params, f"r{id(self)}"
        self.checks, self.asked = {}, []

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


@pytest.fixture
def cat(tmp_path):
    return SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")


def ingest(ctx, files=FILES):
    def answer(r: httpx.Request) -> httpx.Response:
        ctx.asked.append(r.url.path)
        return httpx.Response(200, content=files[r.url.path]) if r.url.path in files else httpx.Response(404)

    return mod.ingest(ctx, httpx.MockTransport(answer), 0)


@pytest.fixture
def loaded(cat):
    ctx = Ctx(cat)
    ingest(ctx)
    mod.refine(ctx)
    ctx.out = mod.build_gold(ctx)
    return ctx


def lines(name: str) -> list[dict[str, str]]:
    with zipfile.ZipFile(io.BytesIO(FILES[ONET])) as archive:
        return list(csv.DictReader(io.StringIO(archive.read(f"db_31_1_csv/{name}.csv").decode())))


def rewritten(name: str, change) -> dict[str, bytes]:
    """The files with one table of the archive changed. ``change`` gives None to leave the table out."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(FILES[ONET])) as old, zipfile.ZipFile(out, "w") as new:
        for member in old.namelist():
            text = old.read(member).decode()
            if member.endswith(f"/{name}.csv"):
                text = change(text)
            if text is not None:
                new.writestr(member, text)
    return {**FILES, ONET: out.getvalue()}


def test_one_row_for_each_occupation(loaded):
    assert all(loaded.checks.values()), loaded.checks
    assert loaded.rows(
        "SELECT occupation_group, ai_exposure_pct, ai_exposure_rank, robot_exposure, preparation, typical_education, "
        f"bachelor_or_more_pct, split_part(top_skills, ',', 1) FROM {GOLD}.fct_occupation "
        "WHERE occupation = 'Computer Programmers'"
    ) == [("Computers and mathematics", 74.51, 1, 0.0, "Considerable", "Bachelor's degree", 88.5, "Programming")]
    assert loaded.rows(f"SELECT count(*), count(ai_exposure_pct) FROM {GOLD}.fct_occupation") == [(50, 47)]
    assert "Computer Programmers" in loaded.out.message


def test_education_with_the_old_and_the_new_question(loaded):
    """Since 2026, O*NET asks about education with other words and another scale."""
    scales = {r["O*NET-SOC Code"]: r["Scale ID"] for r in lines("education") if r["Scale ID"] != "IM"}
    assert set(scales.values()) == {"RL", "RQ"}
    known = {
        c for (c,) in loaded.rows(f"SELECT occupation_code FROM {GOLD}.fct_occupation WHERE typical_education <> ''")
    }
    assert known == set(scales)


def test_the_ai_use_of_a_task_is_found_by_its_words(loaded):
    ((tasks, known, used),) = loaded.rows(
        "SELECT count(*), count(ai_coverage_pct), count(*) FILTER (ai_coverage_pct > 0) "
        f"FROM {GOLD}.fct_occupation_task"
    )
    assert tasks == len(lines("task_statements")) and known > 0.95 * tasks and 0 < used < known / 2
    assert loaded.rows(
        f"SELECT ai_coverage_pct, importance FROM {GOLD}.fct_occupation_task WHERE occupation = 'Software Developers' "
        "AND task LIKE 'Modify existing software to correct errors%'"
    ) == [(96.1, 3.74)]


def test_skills_have_one_importance_and_one_level(loaded):
    pairs = {(r["O*NET-SOC Code"], r["Element ID"]) for f in mod.KINDS for r in lines(f)}
    assert loaded.rows(f"SELECT count(*) FROM {GOLD}.fct_occupation_skill") == [(len(pairs),)]
    assert loaded.rows(
        f"SELECT occupation, level FROM {GOLD}.fct_occupation_skill WHERE skill = 'Mathematics' AND kind = 'Knowledge' "
        "ORDER BY level DESC LIMIT 2"
    ) == [("Mathematicians", 6.65), ("Physicists", 6.63)]
    assert loaded.rows(f"SELECT count(*) FROM {GOLD}.dim_skill WHERE description IS NULL") == [(0,)]


def test_a_title_finds_its_occupation_and_neighbours_have_their_names(loaded):
    assert loaded.rows(f"SELECT occupation FROM {GOLD}.fct_job_title WHERE job_title = 'Barista'") == [
        ("Fast Food and Counter Workers",)
    ]
    assert loaded.rows(
        f"SELECT related_occupation, closeness FROM {GOLD}.fct_related_occupation "
        "WHERE occupation = 'Registered Nurses' ORDER BY position LIMIT 1"
    ) == [("Acute Care Nurses", "Closest")]


def test_groups_compared(loaded):
    groups = dict(loaded.rows(f"SELECT occupation_group, occupations FROM {GOLD}.fct_occupation_group"))
    assert sum(groups.values()) == 50 and set(groups) <= set(GROUPS.values())


def test_versions_that_are_here_are_not_downloaded_again(cat, loaded):
    again = Ctx(cat)
    out = ingest(again)
    assert out.rows_out == 0 and again.asked == ["/database.html", TREE]
    # A new month of the index is read, and O*NET is not
    moved = {name.replace("/2026_12/", "/2027_01/"): content for name, content in FILES.items()}
    moved[TREE] = json.dumps([{"type": "directory", "path": "labor_market_impacts/2027_01"}]).encode()
    newer = Ctx(cat)
    ingest(newer, moved)
    assert ONET not in newer.asked and any("2027_01" in path for path in newer.asked)
    assert newer.rows("SELECT DISTINCT version FROM lakehouse.brz_occupations.ai_task_raw") == [("2027_01",)]


@pytest.mark.parametrize(
    ("files", "says"),
    [
        (rewritten("job_titles", lambda _: None), "it has no job_titles.csv"),
        (
            rewritten("abilities", lambda t: t.replace("Data Value", "Value", 1)),
            "abilities.csv has no column Data Value",
        ),
        ({**FILES, "/database.html": b"<html></html>"}, "no archive of CSV files"),
        ({**FILES, TREE: b"[]"}, "no month"),
        ({**FILES, LATEST + "job_exposure.csv": b"occ_code,title\n"}, "no column observed_exposure"),
    ],
)
def test_another_form_stops_the_load_before_bronze(cat, files, says):
    ctx = Ctx(cat)
    with pytest.raises(SourceError, match=re.escape(says)):
        ingest(ctx, files)
    assert ctx.rows("SELECT count(*) FROM lakehouse.brz_occupations.occupation_raw") == [(0,)]


def test_tasks_with_other_words_than_the_index_stop_the_run(cat, loaded):
    """When O*NET rewrites its tasks, the index does not fit any more. Gold keeps the version that fits."""

    def reworded(text: str) -> str:
        head, rest = text.split("\n", 1)
        return head + "\n" + rest.replace("e", "é")

    files = rewritten("task_statements", reworded)
    files["/database.html"] = files["/database.html"].replace(b"db_31_1_csv", b"db_31_2_csv")
    files["/dl_files/database/db_31_2_csv.zip"] = files[ONET]
    ctx = Ctx(cat)
    ingest(ctx, files)
    with pytest.raises(DataQualityError, match="the AI use is known for"):
        mod.refine(ctx)
    assert ctx.rows(f"SELECT count(ai_coverage_pct) > 0 FROM {GOLD}.fct_occupation_task") == [(True,)]
