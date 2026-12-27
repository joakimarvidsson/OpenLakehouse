"""SQL of the football pipeline (DuckDB)."""

from __future__ import annotations

_CONTINENTAL = (
    "'UEFA Euro', 'Copa América', 'African Cup of Nations', 'AFC Asian Cup', 'Gold Cup', 'CONCACAF Championship', "
    "'Oceania Nations Cup', 'UEFA Nations League', 'CONCACAF Nations League', 'Confederations Cup'"
)
MATCHES_SQL = f"""
WITH typed AS (
  SELECT row_number, try_cast(date AS DATE) AS date, home_team, away_team,
    try_cast(home_score AS INTEGER) AS home_goals, try_cast(away_score AS INTEGER) AS away_goals,
    tournament, city, country, upper(neutral) = 'TRUE' AS is_neutral
  FROM results
), named AS (
  -- Two teams met twice on one day once, in 1974.
  SELECT *, row_number() OVER (PARTITION BY date, home_team, away_team ORDER BY row_number) AS nth FROM typed
)
SELECT concat(n.date, ' ', n.home_team, ' v ', n.away_team, CASE WHEN nth > 1 THEN concat(' (', nth, ')') END)
    AS match_id,
  n.date, n.home_team, n.away_team, n.home_goals, n.away_goals, s.winner AS shootout_winner, n.tournament,
  CASE WHEN n.tournament = 'Friendly' THEN 'friendly'
    WHEN n.tournament = 'FIFA World Cup' THEN 'World Cup'
    WHEN n.tournament LIKE '%qualification%' THEN 'qualification'
    WHEN n.tournament IN ({_CONTINENTAL}) THEN 'continental championship'
    ELSE 'other tournament' END AS kind,
  n.city, n.country, n.is_neutral
FROM named n LEFT JOIN shootouts s
  ON try_cast(s.date AS DATE) = n.date AND s.home_team = n.home_team AND s.away_team = n.away_team AND n.nth = 1
ORDER BY n.date, n.row_number
"""  # noqa: S608

GOALS_SQL = """
SELECT m.match_id, row_number() OVER (PARTITION BY m.match_id ORDER BY g.row_number)::INTEGER AS goal, m.date,
  g.team, CASE WHEN g.team = m.home_team THEN m.away_team ELSE m.home_team END AS opponent, m.tournament, g.scorer,
  try_cast(g.minute AS INTEGER) AS minute, upper(g.penalty) = 'TRUE' AS is_penalty,
  upper(g.own_goal) = 'TRUE' AS is_own_goal
FROM goals g JOIN matches m ON m.date = try_cast(g.date AS DATE) AND m.home_team = g.home_team
  AND m.away_team = g.away_team AND NOT m.match_id LIKE '% (2)'
ORDER BY 1, 2
"""

# ``rated`` is ``matches`` in the same order with the ratings before each match and the forecast.
MATCH_SQL = """
SELECT match_id, date, year(date)::INTEGER AS year, home_team, away_team, home_goals, away_goals,
  CASE WHEN home_goals > away_goals THEN home_team WHEN away_goals > home_goals THEN away_team
    WHEN shootout_winner IS NOT NULL THEN shootout_winner WHEN home_goals IS NOT NULL THEN 'draw' END AS winner,
  shootout_winner IS NOT NULL AS is_decided_on_penalties,
  tournament, kind, city, country, is_neutral, round(home_rating)::INTEGER AS home_rating,
  round(away_rating)::INTEGER AS away_rating,
  round(100 * p_home, 1) AS home_win_pct, round(100 * p_draw, 1) AS draw_pct, round(100 * p_away, 1) AS away_win_pct,
  round(100 * CASE WHEN home_goals > away_goals THEN p_home WHEN home_goals = away_goals THEN p_draw
    WHEN home_goals < away_goals THEN p_away END, 1) AS happened_pct
FROM rated ORDER BY date, match_id
"""

TEAM_MATCH_SQL = """
WITH sides AS (
  SELECT match_id, date, home_team AS team, away_team AS opponent, tournament, kind,
    CASE WHEN is_neutral THEN 'neutral' ELSE 'home' END AS venue, home_goals AS goals_for, away_goals AS goals_against,
    shootout_winner, home_rating AS before, home_rating + change AS after, p_home AS p
  FROM rated WHERE home_goals IS NOT NULL
  UNION ALL
  SELECT match_id, date, away_team, home_team, tournament, kind, CASE WHEN is_neutral THEN 'neutral' ELSE 'away' END,
    away_goals, home_goals, shootout_winner, away_rating, away_rating - change, p_away
  FROM rated WHERE home_goals IS NOT NULL
)
SELECT match_id, team, opponent, date, year(date)::INTEGER AS year, tournament, kind, venue, goals_for, goals_against,
  CASE WHEN goals_for > goals_against THEN 'won' WHEN goals_for < goals_against THEN 'lost' ELSE 'drawn' END AS result,
  CASE WHEN shootout_winner = team THEN 'won' WHEN shootout_winner IS NOT NULL THEN 'lost' END AS penalties,
  round(100 * p, 1) AS win_pct, round(before)::INTEGER AS rating_before, round(after)::INTEGER AS rating_after
FROM sides ORDER BY team, date, match_id
"""

_TALLY = """count(*) AS matches, count(*) FILTER (result = 'won') AS won, count(*) FILTER (result = 'drawn') AS drawn,
    count(*) FILTER (result = 'lost') AS lost, sum(goals_for)::BIGINT AS goals_for,
    sum(goals_against)::BIGINT AS goals_against"""

TEAM_SQL = f"""
WITH teams AS (
  SELECT team, min(date) AS first_match, max(date) AS last_match, {_TALLY},
    count(*) FILTER (kind = 'World Cup') AS world_cup_matches,
    count(*) FILTER (kind = 'World Cup' AND result = 'won') AS world_cup_won,
    arg_max(rating_after, (date, match_id)) AS rating,
    arg_max(rating_after, (date, match_id)) FILTER (date <= newest - INTERVAL 1 YEAR) AS rating_1y_ago,
    max(rating_after) AS best_rating,
    arg_max(date, rating_after) AS best_rating_on,
    max(date) FILTER (tournament IN ('FIFA World Cup', 'FIFA World Cup qualification')) AS last_official
  FROM team_matches, (SELECT max(date) AS newest FROM team_matches) GROUP BY team
), marked AS (
  -- Regions play among themselves, so their ratings say nothing against those of countries.
  SELECT *, last_match > max(last_match) OVER () - INTERVAL 3 YEAR
    AND coalesce(last_official > max(last_match) OVER () - INTERVAL 8 YEAR, false) AS is_ranked
  FROM teams
)
SELECT m.team, c.country_code,
  CASE WHEN is_ranked THEN rank() OVER (PARTITION BY is_ranked ORDER BY rating DESC) END::INTEGER AS place, rating,
  rating_1y_ago, CASE WHEN is_ranked THEN rating - rating_1y_ago END AS change_1y,
  best_rating, best_rating_on, first_match, last_match, matches, won, drawn, lost, goals_for, goals_against,
  world_cup_matches, world_cup_won
FROM marked m LEFT JOIN countries c USING (team) ORDER BY team
"""  # noqa: S608

# Every two teams with a rank, and all others that have met.
PAIRS_SQL = f"""
WITH met AS (
  SELECT team, opponent, {_TALLY}, max(date) AS last_met FROM team_matches GROUP BY ALL
), ranked AS (
  SELECT a.team, b.team AS opponent, a.rating - b.rating AS lead
  FROM teams a JOIN teams b ON a.team <> b.team AND a.place IS NOT NULL AND b.place IS NOT NULL
)
SELECT team, opponent, coalesce(matches, 0) AS matches, coalesce(won, 0) AS won, coalesce(drawn, 0) AS drawn,
  coalesce(lost, 0) AS lost, coalesce(goals_for, 0) AS goals_for, coalesce(goals_against, 0) AS goals_against,
  last_met, lead
FROM met FULL JOIN ranked USING (team, opponent) ORDER BY team, opponent
"""  # noqa: S608

SCORER_SQL = """
SELECT team, scorer, count(*) AS goals, count(*) FILTER (is_penalty) AS penalties,
  count(*) FILTER (tournament = 'FIFA World Cup') AS world_cup_goals, min(date) AS first_goal, max(date) AS last_goal
FROM goals WHERE NOT is_own_goal AND scorer IS NOT NULL GROUP BY ALL ORDER BY team, scorer
"""

YEAR_SQL = """
SELECT year(date)::INTEGER AS year, count(*) AS matches, round(avg(home_goals + away_goals), 2) AS goals_per_match,
  round(100 * avg((home_goals > away_goals)::INTEGER) FILTER (NOT is_neutral), 1) AS home_win_pct,
  round(100 * avg((home_goals = away_goals)::INTEGER), 1) AS draw_pct,
  round(100 * avg((CASE WHEN p_home >= greatest(p_draw, p_away) THEN home_goals > away_goals
    WHEN p_away >= p_draw THEN away_goals > home_goals ELSE home_goals = away_goals END)::INTEGER)
    FILTER (p_home IS NOT NULL), 1) AS forecast_right_pct,
  round(100 * avg((home_goals > away_goals)::INTEGER) FILTER (p_home IS NOT NULL), 1) AS first_team_right_pct,
  round(avg(-ln(CASE WHEN home_goals > away_goals THEN p_home WHEN home_goals = away_goals THEN p_draw
    ELSE p_away END)), 4) AS forecast_log_loss,
  round(avg(-ln(CASE WHEN home_goals > away_goals THEN u_home WHEN home_goals = away_goals THEN u_draw
    ELSE u_away END)), 4) AS usual_log_loss
FROM rated WHERE home_goals IS NOT NULL GROUP BY 1 ORDER BY 1
"""
