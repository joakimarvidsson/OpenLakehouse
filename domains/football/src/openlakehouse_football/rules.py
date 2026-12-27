"""Pandera data contracts of the football tables (ADR-0011). A failure stops the run, and Gold stays as it was."""

from __future__ import annotations

from openlakehouse.quality import pa

_TEXT = pa.Column(str, pa.Check.str_length(min_value=1), nullable=False)
_COUNT = pa.Column(None, pa.Check.ge(0), nullable=False)
_GOALS = pa.Column(None, pa.Check.in_range(0, 50), nullable=False)
_PCT = pa.Column(None, pa.Check.in_range(0, 100), nullable=True)
_RATING = pa.Column(None, pa.Check.in_range(0, 3000), nullable=False)
_YEAR = pa.Column(None, pa.Check.in_range(1872, 2100), nullable=False)


def _adds_up(columns: list[str]) -> pa.Check:
    """Percentages of the three outcomes together, where there is a forecast."""
    return pa.Check(lambda d: d[columns].sum(axis=1).between(99.7, 100.3) | d[columns[0]].isna(), name="adds up to 100")


MATCH = pa.DataFrameSchema(
    {
        "match_id": pa.Column(str, nullable=False, unique=True),
        "year": _YEAR,
        "home_team": _TEXT,
        "away_team": _TEXT,
        "home_goals": pa.Column(None, pa.Check.in_range(0, 50), nullable=True),
        "away_goals": pa.Column(None, pa.Check.in_range(0, 50), nullable=True),
        "tournament": _TEXT,
        "home_rating": _RATING,
        "away_rating": _RATING,
        "happened_pct": _PCT,
    },
    checks=_adds_up(["home_win_pct", "draw_pct", "away_win_pct"]),
)
TEAM_MATCH = pa.DataFrameSchema(
    {
        "team": _TEXT,
        "opponent": _TEXT,
        "goals_for": _GOALS,
        "goals_against": _GOALS,
        "result": pa.Column(str, pa.Check.isin(["won", "drawn", "lost"]), nullable=False),
        "rating_after": _RATING,
    },
    unique=["match_id", "team"],
)
TEAM = pa.DataFrameSchema(
    {
        "team": pa.Column(str, nullable=False, unique=True),
        "country_code": pa.Column(str, pa.Check.str_matches(r"^[A-Z]{3}$"), nullable=True),
        "rating": _RATING,
        "matches": _COUNT,
    },
    checks=pa.Check(lambda d: d["won"] + d["drawn"] + d["lost"] == d["matches"], name="results add up"),
)
PAIR = pa.DataFrameSchema(
    {"team": _TEXT, "opponent": _TEXT, "matches": _COUNT},
    unique=["team", "opponent"],
    checks=_adds_up(["win_pct", "draw_pct", "loss_pct"]),
)
GOAL = pa.DataFrameSchema(
    {
        "team": _TEXT,
        "opponent": _TEXT,
        "minute": pa.Column(None, pa.Check.in_range(0, 150), nullable=True),
    },
    unique=["match_id", "goal"],
)
SCORER = pa.DataFrameSchema(
    {"team": _TEXT, "scorer": _TEXT, "goals": pa.Column(None, pa.Check.ge(1), nullable=False)},
    unique=["team", "scorer"],
)
YEAR = pa.DataFrameSchema(
    {"year": pa.Column(None, pa.Check.in_range(1872, 2100), nullable=False, unique=True), "matches": _COUNT}
)
