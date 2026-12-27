"""Football: every international match since 1872, how strong each team is, and a forecast → Bronze → Silver → Gold
(ADR-0213).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_football.{results,goalscorers,shootouts}_raw``  the three files as delivered, as text
* ``slv_football.matches``, ``slv_football.goals``      typed, one row for each match and goal
* ``gld_football.dim_team``         each team with its rating, place and record
* ``gld_football.fct_match``        each match with the ratings before it and the forecast
* ``gld_football.fct_team_match``   the same matches with a row for each of the two teams
* ``gld_football.fct_pair``         record of each two teams against each other, and who would win today
* ``gld_football.fct_goal``, ``gld_football.fct_scorer``  goals in competitions and who scored them
* ``gld_football.fct_year``         goals, home wins and how good the forecast was in each year
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import duckdb
import numpy as np
import pyarrow as pa
from openlakehouse.config import get_settings
from openlakehouse.lakehouse.tables import conform, ensure_namespace, ensure_table
from openlakehouse.pipelines.base import (
    DataQualityError,
    Join,
    Pipeline,
    Refresh,
    Step,
    StepContext,
    StepOutcome,
)
from openlakehouse.quality import validate
from pyiceberg.schema import Schema
from pyiceberg.types import BooleanType, DateType, DoubleType, IntegerType, LongType, NestedField, StringType
from pyiceberg.types import TimestamptzType as Stamp

from . import rating, rules, source
from . import transforms as sql

RAW = {name: f"brz_football.{name}_raw" for name in source.FILES}
MATCHES, GOALS = "slv_football.matches", "slv_football.goals"
TEAM, MATCH, TEAM_MATCH, PAIR, GOAL, SCORER, YEAR = (
    f"gld_football.{name}"
    for name in ("dim_team", "fct_match", "fct_team_match", "fct_pair", "fct_goal", "fct_scorer", "fct_year")
)
SOURCE = "https://github.com/martj42/international_results"
CREDIT = "Source: Mart Jürisoo and contributors, International football results (CC0)"
KEPT = 0.98  # a new list has at least this share of the matches of the last one

Column = tuple[str, Any, str]
_TEXT, _INT, _BIG, _NUM, _YES, _DAY = StringType(), IntegerType(), LongType(), DoubleType(), BooleanType(), DateType()
_META: list[Column] = [
    ("_batch_id", _TEXT, "Pipeline run that loaded it"),
    ("_ingested_at", Stamp(), "When it was loaded (UTC)"),
]


def _schema(columns: list[Column], key: int = 0) -> Schema:
    """The first ``key`` columns are required and identify a row."""
    return Schema(
        *[NestedField(i, name, kind, required=i <= key, doc=doc) for i, (name, kind, doc) in enumerate(columns, 1)],
        identifier_field_ids=list(range(1, key + 1)),
    )


def _t(ident: str) -> str:
    return f"lakehouse.{ident}"


RAW_SCHEMA = {
    name: _schema(
        [("row_number", _INT, "Row of the file"), *((c, _TEXT, "As delivered") for c in columns), *_META], key=1
    )
    for name, columns in source.FILES.items()
}
_ID: Column = ("match_id", _TEXT, "Day and teams, such as 2026-07-19 Spain v Argentina")
_DATE: Column = ("date", _DAY, "Day of the match")
_YEAR: Column = ("year", _INT, "Year of the match")
_NAME = "Name of today, such as Germany or United States. England, Scotland and Wales have teams of their own"
_TEAM: Column = ("team", _TEXT, f"{_NAME}. Joins to dim_team")
_OPPONENT: Column = ("opponent", _TEXT, "The other team")
_WHAT: list[Column] = [
    ("tournament", _TEXT, "Such as FIFA World Cup, UEFA Euro, FIFA World Cup qualification or Friendly"),
    ("kind", _TEXT, "World Cup, continental championship, qualification, other tournament or friendly"),
]
_PLACE: list[Column] = [
    ("city", _TEXT, "City of the match"),
    ("country", _TEXT, "Country of the match, by its name at that time"),
    ("is_neutral", _YES, "Neither team was at home"),
]
_TEAMS: list[Column] = [
    ("home_team", _TEXT, f"Team named first. {_NAME}. Not at home where is_neutral"),
    ("away_team", _TEXT, "Team named second"),
    ("home_goals", _INT, "Goals with extra time, without a penalty shootout. Empty: not played yet"),
    ("away_goals", _INT, "Goals of the second team"),
]
_RECORD: list[Column] = [
    ("matches", _BIG, "Matches played"),
    ("won", _BIG, "Matches won. One decided by a penalty shootout counts as drawn"),
    ("drawn", _BIG, "Matches drawn"),
    ("lost", _BIG, "Matches lost"),
    ("goals_for", _BIG, "Goals it scored"),
    ("goals_against", _BIG, "Goals it got"),
]
_GOAL: list[Column] = [
    _ID,
    ("goal", _INT, "Number of the goal in the match"),
    _DATE,
    ("team", _TEXT, "Team that the goal counts for"),
    _OPPONENT,
    _WHAT[0],
    ("scorer", _TEXT, "Player who scored it"),
    ("minute", _INT, "Minute of the match. Empty: not known"),
    ("is_penalty", _YES, "Scored from a penalty in the match"),
    ("is_own_goal", _YES, "Scored by a player of the opponent"),
]
MATCHES_SCHEMA = _schema(
    [
        _ID,
        _DATE,
        *_TEAMS,
        ("shootout_winner", _TEXT, "Winner of a penalty shootout. Empty: there was none"),
        *_WHAT,
        *_PLACE,
        *_META,
    ],
    key=1,
)
GOALS_SCHEMA = _schema([*_GOAL, *_META], key=2)
_ONLY = "Only competitions: friendlies are missing, so these are fewer goals than a player has in all"
# Table: columns, how many of them are the key, comment, contract
GOLD: dict[str, tuple[Schema, str, Any]] = {
    ident: (_schema(columns, key), f"{comment}. {CREDIT}", contract)
    for ident, columns, key, comment, contract in (
        (
            TEAM,
            [
                ("team", _TEXT, _NAME),
                (
                    "country_code",
                    _TEXT,
                    "ISO code of three letters, GBR for the four teams of the United Kingdom. Empty: a region or a "
                    "former country. Joins to dim_country",
                ),
                ("place", _INT, "Place by rating, 1 is the strongest. Empty: no longer active, or a region"),
                (
                    "rating",
                    _INT,
                    "Strength (Elo) after its last match. 1500 is a new team, above 2000 is among the best",
                ),
                ("rating_1y_ago", _INT, "Strength one year before the newest match. Empty: no match until then"),
                (
                    "change_1y",
                    _INT,
                    "How much stronger the team became in the last year: rating minus rating_1y_ago. Above zero: "
                    "better, below zero: worse. Empty: no place",
                ),
                (
                    "best_rating",
                    _INT,
                    "Its highest rating ever. Never below rating, so the gap says how much it lost since then",
                ),
                ("best_rating_on", _DAY, "Day of its highest rating"),
                ("first_match", _DAY, "Day of its first match"),
                ("last_match", _DAY, "Day of its last match"),
                *_RECORD,
                ("world_cup_matches", _BIG, "Matches at World Cups, without qualification"),
                ("world_cup_won", _BIG, "Matches won at World Cups. Not titles"),
            ],
            1,
            "Men's national football (soccer) teams with their strength today and their record since 1872",
            rules.TEAM,
        ),
        (
            MATCH,
            [
                _ID,
                _DATE,
                _YEAR,
                *_TEAMS,
                ("winner", _TEXT, "Team that won, also by a penalty shootout, or draw. Empty: not played yet"),
                ("is_decided_on_penalties", _YES, "A penalty shootout decided it"),
                *_WHAT,
                *_PLACE,
                ("home_rating", _INT, "Strength (Elo) of the first team before the match"),
                ("away_rating", _INT, "Strength of the second team before the match"),
                ("home_win_pct", _NUM, "Forecast before the match: the first team wins, %. Empty before 1950"),
                ("draw_pct", _NUM, "Forecast before the match: a draw, %"),
                ("away_win_pct", _NUM, "Forecast before the match: the second team wins, %"),
                ("happened_pct", _NUM, "Forecast for what then happened, %. The smallest are the greatest surprises"),
            ],
            1,
            "Every match of men's national football (soccer) teams since 1872 with a forecast made from the matches "
            "before it. The final of a World Cup is its last match, but in 1950 there was none",
            rules.MATCH,
        ),
        (
            TEAM_MATCH,
            [
                _ID,
                _TEAM,
                _OPPONENT,
                _DATE,
                _YEAR,
                *_WHAT,
                ("venue", _TEXT, "home, away or neutral"),
                ("goals_for", _INT, "Goals of the team"),
                ("goals_against", _INT, "Goals of the opponent"),
                ("result", _TEXT, "won, drawn or lost. Drawn where penalties decided it"),
                ("penalties", _TEXT, "won or lost the penalty shootout. Empty: there was none"),
                ("win_pct", _NUM, "Forecast before the match that the team wins, %. Empty before 1950"),
                ("rating_before", _INT, "Strength (Elo) of the team before the match"),
                ("rating_after", _INT, "Its strength after the match"),
            ],
            2,
            "Matches of each national football team: two rows for a match, one for each team. Filter one team, or "
            "count matches in fct_match",
            rules.TEAM_MATCH,
        ),
        (
            PAIR,
            [
                _TEAM,
                _OPPONENT,
                *_RECORD,
                ("last_met", _DAY, "Day of their last match. Empty: never met"),
                ("win_pct", _NUM, "The team would win today at a neutral place, %. Empty: one of them has no place"),
                ("draw_pct", _NUM, "A draw, %"),
                ("loss_pct", _NUM, "The opponent would win, %"),
            ],
            2,
            "Two national football teams against each other: their record since 1872, and who would win today. Each "
            "pair is there twice, once from each side",
            rules.PAIR,
        ),
        (GOAL, _GOAL, 2, f"Goals of national football teams with the scorer. {_ONLY}", rules.GOAL),
        (
            SCORER,
            [
                ("team", _TEXT, "National team. Joins to dim_team"),
                ("scorer", _TEXT, "Player, such as Cristiano Ronaldo"),
                ("goals", _BIG, "Goals in competitions, without friendlies and own goals"),
                ("penalties", _BIG, "Those of them from penalties"),
                ("world_cup_goals", _BIG, "Those of them at World Cups"),
                ("first_goal", _DAY, "Day of the first"),
                ("last_goal", _DAY, "Day of the last"),
            ],
            2,
            f"Goals of each player for the national football team. {_ONLY}",
            rules.SCORER,
        ),
        (
            YEAR,
            [
                ("year", _INT, "Year"),
                ("matches", _BIG, "Matches played"),
                ("goals_per_match", _NUM, "Goals of both teams in a match on average"),
                ("home_win_pct", _NUM, "Matches at home that the home team won, %"),
                ("draw_pct", _NUM, "Matches that were drawn, %"),
                ("forecast_right_pct", _NUM, "Matches where the most likely outcome happened, %. Empty before 1950"),
                ("first_team_right_pct", _NUM, "The same if one always names the first team, %"),
                ("forecast_log_loss", _NUM, "Mean error of the probabilities (log loss). Smaller is better"),
                ("usual_log_loss", _NUM, "The same if one always says how often each outcome was in earlier years"),
            ],
            1,
            "International football in each year: goals, home wins, and how good the forecast was",
            rules.YEAR,
        ),
    )
}


# ---------------------------------------------------------------------------------------------- helpers
def _stamped(ctx: StepContext, rows: pa.Table) -> pa.Table:
    now = pa.scalar(dt.datetime.now(dt.UTC), pa.timestamp("us", tz="UTC"))
    for name, value in {"_batch_id": ctx.run_id, "_ingested_at": now}.items():
        rows = rows.append_column(name, pa.repeat(value, rows.num_rows))
    return rows


def _all(ctx: StepContext, ident: str) -> pa.Table:
    return ctx.sql(f"SELECT * FROM {_t(ident)}")  # noqa: S608


def _rated(matches: pa.Table) -> tuple[pa.Table, np.ndarray]:
    """The matches with ratings and forecast, and the fit for a match of today."""
    m = matches.to_pydict()
    goals = [None if h is None else (h, a) for h, a in zip(m["home_goals"], m["away_goals"], strict=True)]
    rated = rating.rate(m["home_team"], m["away_team"], goals, m["kind"], m["is_neutral"])
    outcome = np.array([-1 if g is None else 1 + int(np.sign(g[0] - g[1])) for g in goals])
    year = np.array([d.year for d in m["date"]])
    p, usual, today = rating.forecasts(year, rated, outcome)
    columns = {"home_rating": rated.home, "away_rating": rated.away, "change": rated.change}
    for i, name in ((rating.WON, "home"), (rating.DRAWN, "draw"), (rating.LOST, "away")):
        columns |= {f"p_{name}": p[:, i], f"u_{name}": usual[:, i]}
    for name, values in columns.items():
        matches = matches.append_column(name, pa.array(values, from_pandas=True))
    return matches, today


# ---------------------------------------------------------------------------------------------- steps
def ingest(ctx: StepContext, transport: Any = None, wait_s: float = 1.0) -> StepOutcome:
    ensure_namespace(ctx.catalog, "brz_football", {"comment": f"Bronze: football results as delivered. {CREDIT}"})
    url, n = get_settings().football_url.rstrip("/"), 0
    with source.client(transport) as http:
        loaded = {name: source.load(http, url, name, wait_s) for name in source.FILES}
    for name, rows in loaded.items():
        tbl = ensure_table(ctx.catalog, RAW[name], RAW_SCHEMA[name], properties={"comment": f"As delivered. {CREDIT}"})
        tbl.overwrite(conform(_stamped(ctx, rows), tbl), snapshot_properties={"olh.run_id": ctx.run_id})
        ctx.log(f"{name}: {rows.num_rows} rows")
        n += rows.num_rows
    ctx.lineage([SOURCE], list(RAW.values()))
    return StepOutcome(rows_in=n, rows_out=n, message=f"{n} rows of {len(loaded)} files")


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_football", {"comment": f"Silver: checked football results. {CREDIT}"})
    matches, goals = (
        ensure_table(ctx.catalog, ident, schema, properties={"comment": f"{what}, typed. {CREDIT}"})
        for ident, schema, what in ((MATCHES, MATCHES_SCHEMA, "Matches"), (GOALS, GOALS_SCHEMA, "Goals"))
    )
    before = ctx.sql(f"SELECT count(*) AS n FROM {_t(MATCHES)}").to_pylist()[0]["n"]  # noqa: S608
    con = duckdb.connect()
    for name, view in (("results", "results"), ("goalscorers", "goals"), ("shootouts", "shootouts")):
        con.register(view, _all(ctx, RAW[name]))
    con.execute(f"CREATE TABLE matches AS {sql.MATCHES_SQL}")
    scored = con.sql(sql.GOALS_SQL).to_arrow_table()
    ((n, wrong, lost_goals, raw_goals),) = con.sql(
        "SELECT count(*), count(*) FILTER (date IS NULL OR home_team IS NULL OR away_team IS NULL "
        "OR home_team = away_team OR is_neutral IS NULL OR (home_goals IS NULL) <> (away_goals IS NULL) "
        "OR (home_goals IS NULL AND date < today() - 30)), "
        f"(SELECT count(*) FROM goals) - {scored.num_rows}, (SELECT count(*) FROM goals) FROM matches"  # noqa: S608
    ).fetchall()
    checks = [
        ctx.quality(MATCHES, "a day, two teams and a result", wrong <= 0.001 * n, wrong, "at most 0.1%"),
        ctx.quality(MATCHES, "no large part got lost", n >= KEPT * before, n, f"about {before}"),
        ctx.quality(GOALS, "goals belong to a match", lost_goals <= 0.01 * raw_goals, lost_goals, "at most 1%"),
    ]
    if not all(checks):
        raise DataQualityError(
            f"{n} matches, {wrong} of them not complete, {before} were there before, {lost_goals} goals without a match"
        )
    rows = con.sql(
        "SELECT * FROM matches WHERE date IS NOT NULL AND home_team <> away_team AND is_neutral IS NOT NULL "
        "AND (home_goals IS NULL) = (away_goals IS NULL) ORDER BY date, match_id"
    ).to_arrow_table()
    for tbl, data in ((matches, rows), (goals, scored)):
        tbl.overwrite(conform(_stamped(ctx, data), tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage(list(RAW.values()), [MATCHES, GOALS])
    return StepOutcome(rows_in=n, rows_out=rows.num_rows + scored.num_rows, message=f"{rows.num_rows} matches")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_football", {"comment": f"Gold: international football. {CREDIT}"})
    con = duckdb.connect()
    rated, today = _rated(ctx.sql(f"SELECT * FROM {_t(MATCHES)} ORDER BY date, match_id"))  # noqa: S608
    con.register("rated", rated)
    con.register("goals", _all(ctx, GOALS))
    con.register("countries", pa.Table.from_pylist(source.countries()))
    con.execute(f"CREATE TABLE team_matches AS {sql.TEAM_MATCH_SQL}")
    con.execute(f"CREATE TABLE teams AS {sql.TEAM_SQL}")
    pairs = con.sql(sql.PAIRS_SQL).to_arrow_table()
    lead = pairs["lead"].to_numpy(zero_copy_only=False).astype(float)
    p = np.round(100 * rating.probabilities(today, lead), 1)
    pairs = pairs.drop_columns(["lead"])
    for i, name in ((rating.WON, "win_pct"), (rating.DRAWN, "draw_pct"), (rating.LOST, "loss_pct")):
        pairs = pairs.append_column(name, pa.array(p[:, i], from_pandas=True))
    ready = {
        TEAM: con.sql("SELECT * FROM teams ORDER BY team").to_arrow_table(),
        MATCH: con.sql(sql.MATCH_SQL).to_arrow_table(),
        TEAM_MATCH: con.sql("SELECT * FROM team_matches ORDER BY team, date, match_id").to_arrow_table(),
        PAIR: pairs,
        GOAL: con.sql("SELECT * EXCLUDE (_batch_id, _ingested_at) FROM goals ORDER BY 1, 2").to_arrow_table(),
        SCORER: con.sql(sql.SCORER_SQL).to_arrow_table(),
        YEAR: con.sql(sql.YEAR_SQL).to_arrow_table(),
    }
    # Everything is checked before the first table changes.
    for ident, data in ready.items():
        validate(ctx, ident, GOLD[ident][2], data)
    for ident, data in ready.items():
        schema, comment, _ = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([MATCHES, GOALS], list(GOLD))
    best = [*con.sql("SELECT team, rating FROM teams WHERE place = 1").fetchall(), ("nobody", 0)][0]
    return StepOutcome(
        rows_in=rated.num_rows,
        rows_out=sum(data.num_rows for data in ready.values()),
        snapshot_id=ctx.catalog.load_table(MATCH).current_snapshot().snapshot_id,
        message=f"{rated.num_rows:,} matches. The strongest team is {best[0]} with {best[1]} points",
    )


pipeline = Pipeline(
    name="football_medallion",
    title="International football: Bronze → Silver → Gold",
    description="Loads every match of men's national football (soccer) teams since 1872, with goals and penalty "
    "shootouts. Rates how strong each team is after each match, and makes a forecast for each match and for each two "
    "teams of today that is measured against what happened.",
    domain="football",
    example="Which national football teams are the strongest today?",
    refresh=Refresh("0 10 * * 1"),
    joins=(
        Join(TEAM_MATCH, TEAM, "team"),
        Join(PAIR, TEAM, "team"),
        Join(SCORER, TEAM, "team"),
        Join(TEAM, "gld_countries.dim_country", "country_code"),
    ),
    topics=("football", "soccer", "world cup", "national team", "goalscorer", "uefa", "copa américa"),
    steps=[
        Step("ingest", "Download the results, goals and shootouts", ingest, [SOURCE], list(RAW.values())),
        Step("refine", "Give types, and compare with the last list", refine, list(RAW.values()), [MATCHES, GOALS]),
        Step("build_gold", "Rate the teams and make the forecasts", build_gold, [MATCHES, GOALS], list(GOLD)),
    ],
)
