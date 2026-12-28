"""SQL of the hurricanes pipeline. It runs in DuckDB on ``raw`` (Bronze), ``basins``, ``statuses`` and ``landfalls``."""

from __future__ import annotations

from .names import CATEGORIES, CYCLONE, KMH, MPH, NORMAL, STORM


def _in(codes: tuple[str, ...]) -> str:
    return "(" + ", ".join(f"'{c}'" for c in codes) + ")"


def category(wind: str, status: str) -> str:
    """The category of a hurricane, 1 to 5. 0: weaker or another kind of storm."""
    steps = " ".join(f"WHEN {wind} >= {least} THEN {n}" for least, n in CATEGORIES)
    return f"CASE WHEN {status} <> 'HU' THEN 0 {steps} ELSE 0 END"


def strength(category: str, storm: str) -> str:
    return (
        f"CASE WHEN {category} >= 3 THEN 'Major hurricane' WHEN {category} >= 1 THEN 'Hurricane' "
        f"WHEN {storm} THEN 'Tropical storm' ELSE 'Tropical depression' END"
    )


def _rounded(knots: str) -> str:
    """The Center rounds to 5 knots, and tells miles and kilometres an hour rounded to 5 too."""
    return f"(5 * round({knots} * {MPH} / 5))::INT AS wind_mph, (5 * round({knots} * {KMH} / 5))::INT AS wind_kmh"


TYPED_SQL = """
SELECT storm_id, strptime(observed_at, '%Y%m%d%H%M') AS observed_at, name, left(storm_id, 2) AS basin_code,
       right(storm_id, 4)::INT AS season, record, status,
       try_cast(left(latitude, -1) AS DOUBLE) * CASE right(latitude, 1) WHEN 'S' THEN -1 ELSE 1 END AS latitude,
       try_cast(left(longitude, -1) AS DOUBLE) * CASE right(longitude, 1) WHEN 'W' THEN -1 ELSE 1 END AS longitude,
       try_cast(wind AS INT) AS wind_kt, try_cast(pressure AS INT) AS pressure_hpa,
       NOT starts_with(file, 'hurdat2') AS is_preliminary
FROM raw"""

# "Katrina (2005)" names a storm for good: names return every six years.
NAMED_SQL = """
CREATE TABLE named AS
SELECT storm_id, any_value(basin_code) AS basin_code, any_value(season) AS season,
       CASE WHEN any_value(name) = 'UNNAMED' THEN 'Unnamed'
            ELSE upper(left(any_value(name), 1)) || lower(substr(any_value(name), 2)) END AS name,
       CASE WHEN any_value(name) = 'UNNAMED' THEN 'Unnamed ' || left(storm_id, 4)
            ELSE upper(left(any_value(name), 1)) || lower(substr(any_value(name), 2)) END
           || ' (' || any_value(season) || ')' AS storm, bool_or(is_preliminary) AS is_preliminary
FROM typed GROUP BY storm_id"""

TRACK_SQL = f"""
SELECT t.storm_id, t.observed_at, n.storm, n.season, n.basin_code, b.basin, t.latitude, t.longitude,
       s.kind, {category("t.wind_kt", "t.status")} AS category, t.wind_kt, {_rounded("t.wind_kt")}, t.pressure_hpa,
       n.is_preliminary
FROM typed t JOIN named n USING (storm_id) JOIN basins b ON b.basin_code = n.basin_code
LEFT JOIN statuses s USING (status) ORDER BY 1, 2"""  # noqa: S608

LANDFALL_SQL = f"""
SELECT l.storm_id, row_number() OVER (PARTITION BY l.storm_id ORDER BY l.observed_at)::INT AS landfall_no,
       l.observed_at, year(l.observed_at)::INT AS year, n.storm, n.season, n.basin_code, b.basin, l.latitude,
       l.longitude, l.place, l.state_code, l.country_code, l.category,
       {strength("l.category", f"l.status IN {_in(STORM)}")} AS strength, l.wind_kt, {_rounded("l.wind_kt")},
       l.pressure_hpa, l.is_worked_out
FROM (SELECT *, {category("wind_kt", "status")} AS category FROM landfalls) l
JOIN named n USING (storm_id) JOIN basins b ON b.basin_code = n.basin_code ORDER BY 1, 2"""  # noqa: S608

# Accumulated cyclone energy: squares of the wind every six hours while it is a named storm, in 10,000 square knots.
STORM_SQL = f"""
WITH p AS (SELECT *, {category("wind_kt", "status")} AS category FROM typed),
s AS (
    SELECT storm_id, max(category)::INT AS category, bool_or(status IN {_in(STORM)}) AS was_storm,
           coalesce(max(wind_kt) FILTER (status IN {_in(CYCLONE)}), max(wind_kt)) AS wind_kt,
           min(pressure_hpa) AS min_pressure_hpa, min(observed_at)::DATE AS first_day,
           max(observed_at)::DATE AS last_day,
           coalesce(sum(wind_kt * wind_kt) FILTER (status IN {_in(STORM)} AND wind_kt >= 34
               AND hour(observed_at) % 6 = 0 AND minute(observed_at) = 0), 0) / 10000 AS energy
    FROM p GROUP BY 1
),
l AS (
    SELECT storm_id, count(*)::INT AS landfalls, string_agg(place, ', ' ORDER BY first) AS landfall_places
    FROM (SELECT storm_id, place, min(observed_at) AS first FROM fct_landfall GROUP BY ALL) GROUP BY 1
),
u AS (
    SELECT storm_id, max(category)::INT AS category, string_agg(DISTINCT place, ', ' ORDER BY place) AS states
    FROM fct_landfall WHERE country_code = 'USA' GROUP BY 1
)
SELECT s.storm_id, n.storm, n.name, n.season, n.basin_code, b.basin, s.category,
       {strength("s.category", "s.was_storm")} AS strength, s.wind_kt AS max_wind_kt,
       {_rounded("s.wind_kt").replace("AS wind_", "AS max_wind_")}, s.min_pressure_hpa, s.first_day, s.last_day,
       (s.last_day - s.first_day + 1)::INT AS days, s.energy, coalesce(l.landfalls, 0)::INT AS places_hit,
       l.landfall_places, u.storm_id IS NOT NULL AS hit_usa, u.states AS usa_states, u.category AS usa_category,
       n.is_preliminary
FROM s JOIN named n USING (storm_id) JOIN basins b ON b.basin_code = n.basin_code
LEFT JOIN l USING (storm_id) LEFT JOIN u USING (storm_id) ORDER BY 1"""  # noqa: S608

SEASON_SQL = f"""
WITH y AS (
    SELECT basin_code, any_value(basin) AS basin, season,
           count(*) FILTER (strength <> 'Tropical depression')::INT AS named_storms,
           count(*) FILTER (category >= 1)::INT AS hurricanes, count(*) FILTER (category >= 3)::INT AS major_hurricanes,
           count(*) FILTER (category = 5)::INT AS category_5, sum(energy) AS energy,
           count(*) FILTER (usa_category >= 1)::INT AS hurricanes_hit_usa,
           count(*) FILTER (usa_category >= 3)::INT AS major_hurricanes_hit_usa,
           arg_max(storm, (max_wind_kt, -coalesce(min_pressure_hpa, 9999))) AS strongest_storm,
           max(max_wind_mph) AS strongest_wind_mph, min(first_day) AS first_day, max(last_day) AS last_day,
           bool_or(is_preliminary) AS is_preliminary
    FROM fct_storm GROUP BY ALL
),
normal AS (
    SELECT basin_code, sum(named_storms) / 30 AS storms, sum(hurricanes) / 30 AS hurricanes,
           sum(major_hurricanes) / 30 AS major, sum(energy) / 30 AS energy
    FROM y WHERE season BETWEEN {NORMAL[0]} AND {NORMAL[1]} GROUP BY 1
)
SELECT y.basin_code, y.season, y.basin, y.named_storms, y.hurricanes, y.major_hurricanes, y.category_5, y.energy,
       y.hurricanes_hit_usa, y.major_hurricanes_hit_usa, y.strongest_storm, y.strongest_wind_mph,
       n.storms AS normal_named_storms, n.hurricanes AS normal_hurricanes, n.major AS normal_major_hurricanes,
       100 * y.energy / n.energy AS energy_of_normal_pct, y.first_day, y.last_day, y.is_preliminary
FROM y LEFT JOIN normal n USING (basin_code) ORDER BY 1, 2"""  # noqa: S608

# How often a state of the USA is hit
STATE_SQL = """
SELECT state_code, any_value(place) AS state, count(DISTINCT storm_id) FILTER (category >= 1)::INT AS hurricanes,
       count(DISTINCT storm_id) FILTER (category >= 3)::INT AS major_hurricanes,
       count(DISTINCT storm_id) FILTER (category = 0)::INT AS weaker_storms,
       count(DISTINCT storm_id) FILTER (category >= 1 AND year >= (SELECT max(season) FROM fct_storm) - 29)::INT
           AS hurricanes_30_years,
       max(observed_at::DATE) FILTER (category >= 1) AS last_hurricane_day,
       arg_max(storm, observed_at) FILTER (category >= 1) AS last_hurricane,
       max(observed_at::DATE) FILTER (category >= 3) AS last_major_day,
       arg_max(storm, observed_at) FILTER (category >= 3) AS last_major_hurricane,
       arg_max(storm, (wind_kt, -coalesce(pressure_hpa, 9999))) AS strongest_storm, max(wind_mph) AS strongest_wind_mph
FROM fct_landfall WHERE state_code IS NOT NULL GROUP BY 1 ORDER BY hurricanes DESC, 1"""
