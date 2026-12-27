"""How strong each team is, and how likely each outcome of a match was before it began.

The rating is that of chess (Elo) with the weights of the World Football Elo Ratings: after a match the winner takes
points from the loser, more for a surprise, for a win by many goals and for a match that matters. The forecast turns
the difference of two ratings into the probabilities of a win, a draw and a loss (ordered logistic regression). It is
fitted anew for each year on the twenty years before, so no forecast knows a result that came later."""

from __future__ import annotations

from typing import NamedTuple

import numpy as np

START = 1500.0  # rating of a team before its first match
HOME = 100.0  # points that playing at home is worth in the rating. The forecast finds its own number
WEIGHTS = {
    "World Cup": 60,
    "continental championship": 50,
    "qualification": 40,
    "other tournament": 30,
    "friendly": 20,
}
FIRST_YEAR, WINDOW = 1950, 20
LOST, DRAWN, WON = 0, 1, 2  # outcome for the team named first


class Rated(NamedTuple):
    home: np.ndarray  # rating before the match
    away: np.ndarray
    change: np.ndarray  # points that the home team won and the away team lost
    at_home: np.ndarray  # 1 where the first team plays at home, 0 at a neutral place


def rate(home: list[str], away: list[str], goals: list[tuple[int, int] | None], kind: list[str], neutral: list[bool]):
    """Ratings before each match, for matches in the order they were played. ``None``: not played yet."""
    now: dict[str, float] = {}
    out = np.zeros((len(home), 4))
    for i, (h, a, score, k, at_neutral) in enumerate(zip(home, away, goals, kind, neutral, strict=True)):
        before = now.get(h, START), now.get(a, START)
        lead = before[0] - before[1] + (0 if at_neutral else HOME)
        change = 0.0
        if score is not None:
            margin = abs(score[0] - score[1])
            size = 1 if margin < 2 else 1.5 if margin == 2 else (11 + margin) / 8
            result = 0.5 * (1 + np.sign(score[0] - score[1]))
            change = WEIGHTS[k] * size * (result - 1 / (1 + 10 ** (-lead / 400)))
            now[h], now[a] = before[0] + change, before[1] - change
        out[i] = *before, change, not at_neutral
    return Rated(*out.T)


def probabilities(fit: np.ndarray, ahead: np.ndarray, at_home: np.ndarray | float = 0.0) -> np.ndarray:
    """Columns: lost, drawn, won. At a neutral place it is the same from both sides."""
    slope, home, border = fit
    x = slope * np.asarray(ahead, float) / 400 + home * np.asarray(at_home, float)
    lost, not_won = 1 / (1 + np.exp(x + border)), 1 / (1 + np.exp(x - border))
    return np.stack([lost, not_won - lost, 1 - not_won], axis=-1)


def _gradient(fit: np.ndarray, ahead: np.ndarray, at_home: np.ndarray, outcome: np.ndarray) -> np.ndarray:
    """Of the mean log likelihood."""
    p = probabilities(fit, ahead, at_home)
    lost, not_won, nothing = p[:, 0], 1 - p[:, 2], np.zeros(len(p))
    d_lost, d_not_won = lost * (1 - lost), not_won * (1 - not_won)
    happened = np.choose(outcome, p.T).clip(1e-12)
    low = np.choose(outcome, [d_lost, -d_lost, nothing]) / happened
    high = np.choose(outcome, [nothing, d_not_won, -d_not_won]) / happened
    return np.array([-(ahead / 400 * (low + high)).mean(), -(at_home * (low + high)).mean(), (high - low).mean()])


def fitted(ahead: np.ndarray, at_home: np.ndarray, outcome: np.ndarray) -> np.ndarray:
    """What 400 points and playing at home are worth, and how wide the range of a draw is. Newton's method: the
    likelihood has one maximum."""
    fit = np.array([2.0, 0.5, 0.6])
    for _ in range(50):
        g = _gradient(fit, ahead, at_home, outcome)
        hessian = [(_gradient(fit + s, ahead, at_home, outcome) - g) / 1e-5 for s in np.eye(3) * 1e-5]
        move = np.linalg.lstsq(np.array(hessian), g)[0]
        size = np.abs(move).max()
        fit = fit - move * min(1, 0.5 / max(size, 1e-12))
        if size < 1e-8:
            break
    return fit


def forecasts(year: np.ndarray, rated: Rated, outcome: np.ndarray):
    """Probabilities of each match since ``FIRST_YEAR`` (NaN before) and of what happens in each year on average before
    it, and the fit for a match of today. ``outcome`` is -1 where a match is not played yet."""
    ahead, at_home = rated.home - rated.away, rated.at_home
    p, usual = np.full((len(year), 3), np.nan), np.full((len(year), 3), np.nan)
    played = outcome >= 0
    for y in np.unique(year[year >= FIRST_YEAR]):
        before = played & (year < y) & (year >= y - WINDOW)
        if len(np.unique(outcome[before])) < 3:
            continue  # nothing to learn from
        now = year == y
        p[now] = probabilities(fitted(ahead[before], at_home[before], outcome[before]), ahead[now], at_home[now])
        usual[now] = np.bincount(outcome[before], minlength=3) / before.sum()
    recent = played & (year > year[played].max() - WINDOW)
    return p, usual, fitted(ahead[recent], at_home[recent], outcome[recent])
