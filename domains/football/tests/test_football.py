"""The football pipeline on real rows of the source: matches among 21 teams and all World Cups. ``live.py`` asks the
source."""

from __future__ import annotations

import csv
import io
import re
import zipfile
from pathlib import Path

import duckdb
import httpx
import numpy as np
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_football import pipeline as mod
from openlakehouse_football import rating, source
from pyiceberg.catalog.sql import SqlCatalog

with zipfile.ZipFile(Path(__file__).parents[3] / "infra/compose/fixtures/football.zip") as z:
    FILES = {name: z.read(name).decode() for name in z.namelist()}
ROWS = list(csv.DictReader(io.StringIO(FILES["results.csv"])))
GOLD = "lakehouse.gld_football"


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
    """The site, with changes to its files."""

    def __init__(self):
        self.files = dict(FILES)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=self.files[request.url.path.rsplit("/", 1)[1]].encode())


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
    folder = tmp_path_factory.mktemp("football")
    return steps(Ctx(SqlCatalog("t", uri=f"sqlite:///{folder}/c.db", warehouse=f"file://{folder}/wh")), Site())


def test_from_download_to_gold(loaded):
    ((n,),) = loaded.rows(f"SELECT count(*) FROM {GOLD}.fct_match")
    assert n == len(ROWS)
    assert loaded.rows(
        "SELECT match_id, home_goals, away_goals, winner, is_decided_on_penalties, country, kind "
        f"FROM {GOLD}.fct_match WHERE tournament = 'FIFA World Cup' AND year = 2022 ORDER BY date DESC LIMIT 1"
    ) == [("2022-12-18 Argentina v France", 3, 3, "Argentina", True, "Qatar", "World Cup")]


def test_a_match_has_a_row_for_each_team(loaded):
    rows = loaded.rows(
        "SELECT team, venue, goals_for, goals_against, result, penalties, rating_after - rating_before "
        f"FROM {GOLD}.fct_team_match WHERE match_id = '2014-07-08 Brazil v Germany' ORDER BY team"
    )
    (brazil, germany) = rows
    assert brazil[:6] == ("Brazil", "home", 1, 7, "lost", None)
    assert germany[:6] == ("Germany", "away", 7, 1, "won", None)
    assert germany[6] > 50 and abs(germany[6] + brazil[6]) <= 1


def test_two_matches_on_one_day_are_two(loaded):
    rows = loaded.rows(
        "SELECT match_id, home_goals, away_goals "
        f"FROM {GOLD}.fct_match WHERE home_team = 'Tahiti' AND date = DATE '1974-02-17' ORDER BY 1"
    )
    assert rows == [("1974-02-17 Tahiti v New Caledonia", 2, 1), ("1974-02-17 Tahiti v New Caledonia (2)", 1, 2)]


def test_records_add_up_to_the_matches(loaded):
    theirs = [r for r in ROWS if {"England", "Scotland"} == {r["home_team"], r["away_team"]}]
    ((matches, won, drawn, lost, goals),) = loaded.rows(
        f"SELECT matches, won, drawn, lost, goals_for FROM {GOLD}.fct_pair "
        "WHERE team = 'Scotland' AND opponent = 'England'"
    )
    assert matches == len(theirs) == won + drawn + lost
    assert goals == sum(int(r["home_score" if r["home_team"] == "Scotland" else "away_score"]) for r in theirs)


def test_teams_that_ended_and_regions_have_no_place(loaded):
    rows = dict(loaded.rows(f"SELECT team, place FROM {GOLD}.dim_team WHERE team IN ('Yugoslavia', 'Jersey', 'Spain')"))
    assert rows["Yugoslavia"] is None and rows["Jersey"] is None and rows["Spain"] >= 1
    codes = dict(loaded.rows(f"SELECT team, country_code FROM {GOLD}.dim_team"))
    assert codes["Scotland"] == "GBR" and codes["South Korea"] == "KOR" and codes["Yugoslavia"] is None


def test_the_change_within_a_year_compares_the_last_match_before_it(loaded):
    rows = loaded.rows(
        f"""
        WITH newest AS (SELECT max(date) AS day FROM {GOLD}.fct_team_match),
        before AS (
          SELECT team, arg_max(rating_after, (date, match_id)) AS rating FROM {GOLD}.fct_team_match, newest
          WHERE date <= day - INTERVAL 1 YEAR GROUP BY team
        )
        SELECT t.place, t.rating, t.rating_1y_ago, t.change_1y, b.rating AS expected, t.best_rating
        FROM {GOLD}.dim_team t LEFT JOIN before b USING (team)
        """
    )
    assert all(ago == expected and best >= now for _, now, ago, _, expected, best in rows)
    ranked = [(now, ago, change) for place, now, ago, change, _, _ in rows if place is not None and ago is not None]
    assert ranked and all(change == now - ago for now, ago, change in ranked)
    assert any(change > 0 for *_, change in ranked) and any(change < 0 for *_, change in ranked)
    assert all(change is None for place, _, _, change, _, _ in rows if place is None)


def test_scorers_without_friendlies_and_own_goals(loaded):
    ((goals, cup),) = loaded.rows(
        f"SELECT goals, world_cup_goals FROM {GOLD}.fct_scorer WHERE scorer = 'Miroslav Klose' AND team = 'Germany'"
    )
    assert cup == 16 and goals >= 16
    assert not loaded.rows(f"SELECT * FROM {GOLD}.fct_goal WHERE tournament = 'Friendly'")


def test_the_forecast_is_better_than_guessing(loaded):
    ((forecast, usual, right, first),) = loaded.rows(
        "SELECT sum(forecast_log_loss * matches) / sum(matches), sum(usual_log_loss * matches) / sum(matches), "
        "sum(forecast_right_pct * matches) / sum(matches), sum(first_team_right_pct * matches) / sum(matches) "
        f"FROM {GOLD}.fct_year WHERE year >= 1990"
    )
    assert forecast < usual - 0.05 and right > first + 5


def test_a_forecast_does_not_know_what_came_later(run):
    """The same forecasts for 2010 when the results after it are others."""
    question = (
        "SELECT match_id, home_win_pct, draw_pct, home_rating "
        f"FROM {GOLD}.fct_match WHERE date <= '2010-12-31' ORDER BY 1"
    )
    before = run().rows(question)
    lines = FILES["results.csv"].splitlines()
    changed = [re.sub(r",\d+,\d+,", ",0,9,", line, count=1) if line[:4] > "2010" else line for line in lines]
    changed[0] = lines[0]
    run.site.files["results.csv"] = "\n".join(changed)
    assert run().rows(question) == before


def test_a_match_that_is_not_played_yet_has_a_forecast(run):
    run.site.files["results.csv"] += "2027-06-01,Brazil,Jersey,NA,NA,Friendly,Rio de Janeiro,Brazil,FALSE\n"
    ctx = run()
    ((goals, winner, win, happened),) = ctx.rows(
        f"SELECT home_goals, winner, home_win_pct, happened_pct FROM {GOLD}.fct_match WHERE year = 2027"
    )
    assert goals is None and winner is None and win > 50 and happened is None
    assert not ctx.rows(f"SELECT * FROM {GOLD}.fct_team_match WHERE year = 2027")


@pytest.mark.parametrize("name", ["results.csv", "goalscorers.csv"])
def test_a_list_with_a_large_part_missing_changes_nothing(run, name):
    before = run().rows(f"SELECT count(*) FROM {GOLD}.fct_match")
    lines = FILES["results.csv"].splitlines(keepends=True)
    if name == "results.csv":
        run.site.files[name] = "".join(lines[: len(lines) // 2])
    else:
        run.site.files[name] = FILES[name].replace("Germany,", "Prussia,")
    with pytest.raises(DataQualityError):
        run()
    assert Ctx(run.catalog).rows(f"SELECT count(*) FROM {GOLD}.fct_match") == before


def test_a_file_without_a_column_is_said(run):
    run.site.files["results.csv"] = FILES["results.csv"].replace("neutral", "venue", 1)
    with pytest.raises(source.SourceError, match="no column neutral"):
        run()


def test_ratings_move_by_the_known_formula():
    """A new team wins by one goal at a neutral place in a friendly: half of 20 points."""
    rated = rating.rate(["A", "A"], ["B", "B"], [(1, 0), (0, 0)], ["friendly", "friendly"], [True, True])
    assert rated.change[0] == 10 and rated.home[1] == 1510 and rated.away[1] == 1490
    assert rated.change[1] == pytest.approx(-20 * (1 / (1 + 10 ** (-20 / 400)) - 0.5))


def test_the_fit_finds_the_numbers_that_made_the_data():
    rng = np.random.default_rng(1)
    ahead, at_home = rng.normal(0, 250, 60_000), (rng.random(60_000) < 0.7).astype(float)
    truth = np.array([1.9, 0.6, 0.65])
    p = rating.probabilities(truth, ahead, at_home)
    outcome = (rng.random(len(ahead))[:, None] > p.cumsum(axis=1)).sum(axis=1).clip(0, 2)
    assert rating.fitted(ahead, at_home, outcome) == pytest.approx(truth, abs=0.1)
    assert p.sum(axis=1) == pytest.approx(1)


def test_at_a_neutral_place_both_sides_get_the_same_forecast(loaded):
    assert loaded.rows(
        f"SELECT count(*) > 100, bool_and(a.win_pct = b.loss_pct AND a.draw_pct = b.draw_pct) FROM {GOLD}.fct_pair a "
        f"JOIN {GOLD}.fct_pair b ON a.team = b.opponent AND a.opponent = b.team"
    ) == [(True, True)]


def test_all_codes_are_known():
    rows = source.countries()
    assert len({r["team"] for r in rows}) == len(rows) > 200
    assert all(re.fullmatch("[A-Z]{3}", r["country_code"]) for r in rows)
