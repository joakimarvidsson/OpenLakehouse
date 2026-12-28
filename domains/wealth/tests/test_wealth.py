"""The wealth pipeline on the files of the Federal Reserve as they were on 2026-12-28. ``live.py`` asks the source."""

from __future__ import annotations

import csv
import io
import re
import zipfile
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_wealth import pipeline as mod
from openlakehouse_wealth import source
from openlakehouse_wealth.names import GROUPS, ITEMS
from pyiceberg.catalog.sql import SqlCatalog

ARCHIVE = (Path(__file__).parents[3] / "infra/compose/fixtures/wealth.zip").read_bytes()
with zipfile.ZipFile(io.BytesIO(ARCHIVE)) as z:
    FILES = {name: z.read(name).decode() for name in z.namelist()}
GOLD = "lakehouse.gld_wealth"
WEALTH, GENERATION = "dfa-networth-levels-detail.csv", "dfa-generation-levels-detail.csv"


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


def packed(files: dict[str, str]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return out.getvalue()


def ingest(ctx: Ctx, body: bytes = ARCHIVE, status: int = 200):
    return mod.ingest(ctx, httpx.MockTransport(lambda _: httpx.Response(status, content=body)), 0)


def _new(folder) -> Ctx:
    return Ctx(SqlCatalog("t", uri=f"sqlite:///{folder}/c.db", warehouse=f"file://{folder}/wh"))


@pytest.fixture
def ctx(tmp_path) -> Ctx:
    return _new(tmp_path)


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> Ctx:
    ctx = _new(tmp_path_factory.mktemp("wealth"))
    ctx.first = ingest(ctx)
    mod.refine(ctx)
    ctx.out = mod.build_gold(ctx)
    assert all(ctx.checks.values()), ctx.checks
    return ctx


def given(file: str, quarter: str, category: str) -> dict[str, float]:
    """The figures of the source, without the code of the pipeline."""
    for row in csv.DictReader(io.StringIO(FILES[file])):
        if (row["Date"], row["Category"]) == (quarter, category):
            return {k: float(v) for k, v in row.items() if k not in ("Date", "Category") and v}
    raise AssertionError((file, quarter, category))


def test_the_top_1_percent_are_two_groups_of_the_source(built):
    top, rest = (given(WEALTH, "2026:Q3", c) for c in ("TopPt1", "RemainingTop1"))
    everyone = [given(WEALTH, "2026:Q3", c) for c in ("TopPt1", "RemainingTop1", "Next9", "Next40", "Bottom50")]
    ((worth, share, households, of_households, stocks),) = built.rows(
        "SELECT net_worth_usd, share_of_net_worth_pct, households, share_of_households_pct, share_of_all_stocks_pct "
        f"FROM {GOLD}.fct_group WHERE group_name = 'Top 1%'"
    )
    assert worth == (top["Net worth"] + rest["Net worth"]) * 1e6
    assert share == pytest.approx(100 * worth / 1e6 / sum(g["Net worth"] for g in everyone)) and 28.9 < share < 29.1
    assert households == top["Household count"] + rest["Household count"] and of_households == pytest.approx(
        1, abs=0.01
    )
    name = "Corporate equities and mutual fund shares"
    assert stocks == pytest.approx(100 * (top[name] + rest[name]) / sum(g[name] for g in everyone))
    assert built.out.message == "2026-09-30: the top 1% own 29.0% of the wealth, the bottom 50% 2.5%"


def test_how_rich_one_must_be_is_that_of_the_last_survey(built):
    limits = dict(
        (name, (usd, str(day)))
        for name, usd, day in built.rows(
            f"SELECT group_name, minimum_to_be_in_it_usd, minimum_quarter FROM {GOLD}.fct_group "
            "WHERE minimum_to_be_in_it_usd IS NOT NULL"
        )
    )
    assert "Minimum Wealth Cutoff" not in given(WEALTH, "2026:Q3", "TopPt1")
    for group, (file, code, column) in {
        "Top 0.1%": (WEALTH, "TopPt1", "Minimum Wealth Cutoff"),
        "Top 1%": (WEALTH, "RemainingTop1", "Minimum Wealth Cutoff"),
        "Top 10%": (WEALTH, "Next9", "Minimum Wealth Cutoff"),
        "Income top 1%": ("dfa-income-levels-detail.csv", "pct99to100", "Minimum Income Cutoff"),
    }.items():
        assert limits[group] == (given(file, "2025:Q3", code)[column], "2025-09-30")
    assert not {"All households", "Bottom 50%", "Income bottom 20%"} & set(limits)


def test_a_group_begins_when_it_has_households(built):
    assert given(GENERATION, "1989:Q3", "Millennial")["Household count"] == 0
    ((first, share, change),) = built.rows(
        f"SELECT first_quarter, share_of_net_worth_first_pct, share_change_points FROM {GOLD}.fct_group "
        "WHERE group_name = 'Millennials and younger'"
    )
    assert str(first) == "2001-09-30" and 0 <= share < 0.1 and change > 10
    assert built.rows(f"SELECT count(*) FROM {GOLD}.fct_group_quarter WHERE households = 0") == [(0,)]


def test_what_a_group_owns_and_owes_adds_up(built):
    off = built.rows(
        "SELECT max(abs(own - assets_usd) / assets_usd), max(abs(owe - debts_usd) / assets_usd), "
        "max(abs(assets_usd - debts_usd - net_worth_usd) / assets_usd) FROM (SELECT group_code, quarter_end, "
        "sum(value_usd) FILTER (kind = 'asset') AS own, sum(value_usd) FILTER (kind = 'debt') AS owe "
        f"FROM {GOLD}.fct_holding_quarter GROUP BY ALL) JOIN {GOLD}.fct_group_quarter USING (group_code, quarter_end)"
    )
    assert max(off[0]) < mod.TOLERANCE
    ((homes, each),) = built.rows(
        f"SELECT pct_of_group, per_household_usd FROM {GOLD}.fct_holding_quarter "
        "WHERE group_name = 'Bottom 50%' AND item = 'Homes' AND quarter_end = DATE '2026-09-30'"
    )
    half = given(WEALTH, "2026:Q3", "Bottom50")
    assert homes == pytest.approx(100 * half["Real estate"] / half["Assets"])
    assert each == pytest.approx(1e6 * half["Real estate"] / half["Household count"])


def test_the_groups_of_each_grouping_are_all_households(built):
    for grouping, share, households in built.rows(
        "SELECT f.grouping, sum(share_of_net_worth_pct), sum(share_of_households_pct) "
        f"FROM {GOLD}.fct_group f JOIN {GOLD}.dim_group USING (group_code) "
        "WHERE NOT is_combined GROUP BY 1"
    ):
        assert (share, households) == (pytest.approx(100, abs=0.01), pytest.approx(100, abs=0.01)), grouping


def test_every_table_joins_its_dimensions(built):
    for j in mod.pipeline.joins:
        assert built.rows(
            f"SELECT count(*) FROM lakehouse.{j.table} ANTI JOIN lakehouse.{j.to} USING ({j.column})"
        ) == [(0,)]
    assert built.rows(f"SELECT count(*) FROM {GOLD}.dim_group") == [(len(GROUPS),)]
    assert built.rows(f"SELECT count(DISTINCT item) FROM {GOLD}.fct_holding_quarter") == [(len(ITEMS),)]


def test_the_same_archive_is_read_once_and_a_new_one_replaces_it(ctx):
    n = ingest(ctx).rows_out
    assert ingest(ctx).rows_out == 0
    files = FILES | {WEALTH: "".join(x for x in FILES[WEALTH].splitlines(True) if not x.startswith("2026:Q3"))}
    assert 0 < ingest(ctx, packed(files)).rows_out < n
    assert ctx.rows("SELECT count(DISTINCT digest) FROM lakehouse.brz_wealth.figures_raw") == [(1,)]


@pytest.mark.parametrize(
    ("old", "new", "problem"),
    [
        ("2026:Q3,TopPt1", "2026:Q3,TopPt2", "2 groups lack a quarter, groups that are not known or missing: TopPt2"),
        ("2025:Q3,", "2027:Q3,", "lack a quarter"),
        ("24154353", "34154353", "the items by"),
        ("23961593", "n/a", "1 figures are no numbers"),
    ],
)
def test_wrong_figures_stop_the_run(ctx, old, new, problem):
    assert old in FILES[WEALTH]
    ingest(ctx, packed(FILES | {WEALTH: FILES[WEALTH].replace(old, new)}))
    with pytest.raises(DataQualityError, match=problem):
        mod.refine(ctx)


@pytest.mark.parametrize(
    ("body", "status", "problem"),
    [
        (b"<html>", 200, "another form"),
        (packed({k: v for k, v in FILES.items() if k != GENERATION}), 200, "another form"),
        (packed(FILES | {WEALTH: "Quarter,Group\n"}), 200, "does not begin"),
        (packed(FILES | {WEALTH: FILES[WEALTH] + "Note,x\n"}), 200, "no quarter"),
        (b"", 404, "HTTP 404"),
    ],
)
def test_a_source_in_another_form_is_told(ctx, body, status, problem):
    with pytest.raises(source.SourceError, match=problem):
        ingest(ctx, body, status)
