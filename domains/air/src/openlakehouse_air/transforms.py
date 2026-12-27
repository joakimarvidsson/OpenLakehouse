"""SQL of the air pipeline, and what the pollutants are. The limits are the National Ambient Air Quality Standards:
https://www.epa.gov/criteria-air-pollutants/naaqs-table"""

from __future__ import annotations

from typing import NamedTuple

OZONE, FINE_DUST, COARSE_DUST, NO2, SO2, CO, LEAD = "ozone", "PM2.5", "PM10", "NO2", "SO2", "CO", "lead"


class Pollutant(NamedTuple):
    codes: tuple[str, ...]  # in the source, the one to prefer first
    name: str
    unit: str
    figure: str  # what the level of a year is
    level: str  # SQL
    limit: float | None
    above: float | None  # the first level that is above the limit, after the rounding that the limit asks for
    comes_from: str
    times: int = 1  # from the unit of the source to ours


POLLUTANTS: dict[str, Pollutant] = {
    OZONE: Pollutant(
        ("44201",),
        "Ozone near the ground",
        "ppb",
        "Fourth highest day of the year, highest mean of 8 hours",
        "max_4",
        70,
        71,
        "Forms in sunlight from exhaust gases of traffic, industry and wildfires",
        1000,
    ),
    FINE_DUST: Pollutant(
        ("88101",),
        "Fine particles, up to 2.5 micrometers",
        "micrograms per m3",
        "Mean of the year",
        "mean",
        9,
        9.05,
        "Smoke of wildfires and wood, traffic, power plants, industry",
    ),
    COARSE_DUST: Pollutant(
        ("81102",),
        "Particles up to 10 micrometers",
        "micrograms per m3",
        "Second highest day of the year, mean of 24 hours",
        "max_2",
        150,
        155,
        "Dust of deserts, dry lakes, fields, roads and building sites, smoke",
    ),
    NO2: Pollutant(
        ("42602",),
        "Nitrogen dioxide",
        "ppb",
        "98th percentile of the days, highest hour",
        "p98",
        100,
        100.5,
        "Traffic and power plants",
    ),
    SO2: Pollutant(
        ("42401",),
        "Sulfur dioxide",
        "ppb",
        "99th percentile of the days, highest hour",
        "p99",
        75,
        75.5,
        "Coal, oil and metal works, volcanoes",
    ),
    CO: Pollutant(
        ("42101",),
        "Carbon monoxide",
        "ppm",
        "Second highest mean of 8 hours in the year",
        "coalesce(max_2_apart, max_2)",
        9,
        9.5,
        "Engines of cars, wildfires",
    ),
    LEAD: Pollutant(
        ("14129", "12128"),
        "Lead",
        "micrograms per m3",
        "Mean of the year. The limit, 0.15, is about three months, so it is not compared",
        "mean",
        None,
        None,
        "Petrol until the 1980s, metal works and small aircraft since then",
    ),
}
CATEGORIES = {  # of the air quality index, with their last value
    "good": 50,
    "moderate": 100,
    "unhealthy for sensitive groups": 150,
    "unhealthy": 200,
    "very unhealthy": 300,
    "hazardous": None,
}
SETTINGS = {"RURAL": "country", "SUBURBAN": "suburb", "URBAN AND CENTER CITY": "city"}
STATES = dict(
    zip(
        range(1, 57),
        "AL AK - AZ AR CA - CO CT DE DC FL GA - HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC "
        "ND OH OK OR PA - RI SC SD TN TX UT VT VA - WA WV WI WY".split(),
        strict=True,
    )
) | {60: "AS", 66: "GU", 69: "MP", 72: "PR", 78: "VI"}
TREND_YEARS = (1980, 1990, 2000, 2010, 2020)
TREND_SHARE = 0.75  # of the years that a station of a trend must have


def _case(of: str, pairs: dict, other: str = "NULL") -> str:
    def text(value: object) -> str:
        return "NULL" if value is None else str(value) if isinstance(value, int | float) else f"'{value}'"

    cases = " ".join(f"WHEN {text(k)} THEN {v if isinstance(v, Raw) else text(v)}" for k, v in pairs.items())
    return f"CASE {of} {cases} ELSE {other} END"


class Raw(str):
    """SQL and not a text."""


_STATE = _case("state", {f"{k:02}": v for k, v in STATES.items() if v != "-"})
_CATEGORY = (
    "CASE "
    + " ".join(f"WHEN aqi <= {last} THEN '{name}'" for name, last in CATEGORIES.items() if last)
    + " ELSE 'hazardous' END"
)
# Stations near the border in Mexico and Canada are not in a state, and are left out.
DAYS_SQL = f"""
SELECT * REPLACE ({_CATEGORY} AS category) FROM (
    SELECT state || county AS county_code, day::DATE AS day, year(day::DATE)::INT AS year, {_STATE} AS state_code,
           aqi::INT AS aqi, lower(category) AS category, lower(category) AS their_category,
           CASE pollutant WHEN 'Ozone' THEN '{OZONE}' ELSE pollutant END AS main_pollutant,
           station AS station_id, stations::INT AS stations
    FROM days_raw) WHERE state_code IS NOT NULL ORDER BY day, county_code"""  # noqa: S608

_CODES = {code: name for name, p in POLLUTANTS.items() for code in p.codes}
_NUMBERS = "valid_days mean max_1 max_2 max_2_apart max_4 p99 p98".split()
MONITORS_SQL = f"""
WITH typed AS (
    SELECT state || '-' || county || '-' || site AS station_id, {_case("parameter", _CODES)} AS pollutant,
           part::INT AS year, parameter, poc::INT AS poc, duration, {_STATE} AS state_code,
           state || county AS county_code, complete = 'Y' AS is_complete, event_type, left(max_1_at, 10)::DATE AS highest_on,
           {", ".join(f"{c}::DOUBLE AS {c}" for c in _NUMBERS)}
    FROM monitors_raw
), scaled AS (SELECT *, {_case("pollutant", {n: p.times for n, p in POLLUTANTS.items()})} AS times FROM typed)
SELECT station_id, pollutant, year, state_code, county_code,
       round(times * {_case("pollutant", {n: Raw(p.level) for n, p in POLLUTANTS.items()})}, 4) AS level,
       round(times * mean, 4) AS mean, round(times * max_1, 4) AS highest, highest_on,
       valid_days::INT AS days, is_complete, parameter, poc, duration
FROM scaled WHERE state_code IS NOT NULL
-- One row for each monitor: the one with the days of smoke and dust, if there are two.
QUALIFY row_number() OVER (PARTITION BY station_id, parameter, year, poc, duration ORDER BY event_type) = 1
ORDER BY 1, 2, 3, parameter, poc, duration"""  # noqa: E501, S608

_HAS_PLACE = "latitude::DOUBLE <> 0 AND longitude::DOUBLE <> 0"
STATIONS_SQL = f"""
WITH named AS (
    SELECT *, state || '-' || county || '-' || site AS station_id, {_STATE} AS state_code,
           CASE WHEN city ILIKE 'not in a city' THEN NULL ELSE city END AS town
    FROM stations_raw
)
SELECT station_id, coalesce(name, town, county_name || ' ' || site) AS name, town AS city, county_name AS county,
       state || county AS county_code, state_code, state_name AS state, metro_area,
       CASE WHEN {_HAS_PLACE} THEN round(latitude::DOUBLE, 5) END AS latitude,
       CASE WHEN {_HAS_PLACE} THEN round(longitude::DOUBLE, 5) END AS longitude,
       CASE WHEN elevation::DOUBLE <> 0 THEN round(elevation::DOUBLE)::INT END AS elevation_m,
       {_case("setting", SETTINGS)} AS setting,
       CASE WHEN land_use <> 'UNKNOWN' THEN lower(land_use) END AS land_use,
       opened::DATE AS opened_on, closed::DATE AS closed_on
FROM named WHERE state_code IS NOT NULL ORDER BY station_id"""  # noqa: S608

# ---------------------------------------------------------------------------------------------- Gold
_BAD = "aqi > 100"
_COUNTS = f"""count(*) AS days,
    count(*) FILTER (aqi <= 50) AS good_days,
    count(*) FILTER ({_BAD}) AS unhealthy_days,
    count(*) FILTER (aqi > 150) AS very_bad_days,
    round(100.0 * count(*) FILTER ({_BAD}) / count(*), 2) AS unhealthy_pct,
    count(*) FILTER ({_BAD} AND main_pollutant = '{OZONE}') AS unhealthy_ozone_days,
    count(*) FILTER ({_BAD} AND main_pollutant = '{FINE_DUST}') AS unhealthy_pm25_days,
    max(aqi) AS highest_aqi,
    median(aqi)::DOUBLE AS median_aqi"""
COUNTY_YEAR_SQL = f"""
SELECT county_code, year, any_value(state_code) AS state_code, {{whole}} AS is_whole, {_COUNTS}
FROM {{days}} GROUP BY 1, 2 ORDER BY 1, 2"""  # noqa: S608
STATE_YEAR_SQL = f"""
SELECT state_code, year, {{whole}} AS is_whole, count(DISTINCT county_code) AS counties, {_COUNTS}
FROM {{days}} GROUP BY 1, 2 ORDER BY 1, 2"""  # noqa: S608
_PREFERRED = _case("parameter", {code: i for p in POLLUTANTS.values() for i, code in enumerate(p.codes)})
STATION_YEAR_SQL = f"""
SELECT station_id, pollutant, year, state_code, county_code, year <= {{newest}} AS is_whole, level,
       level >= {_case("pollutant", {n: p.above for n, p in POLLUTANTS.items()})} AS above_limit,
       mean, highest, highest_on, days, is_complete
FROM {{monitors}}
-- A station can have several monitors for the same pollutant.
QUALIFY row_number() OVER (
    PARTITION BY station_id, pollutant, year ORDER BY is_complete DESC, {_PREFERRED}, days DESC, duration DESC, poc) = 1
ORDER BY 1, 2, 3"""  # noqa: S608
STATION_SQL = """
SELECT s.*, m.first_year, m.last_year, m.pollutants
FROM {stations} s LEFT JOIN (
    SELECT station_id, min(year) AS first_year, max(year) AS last_year,
           string_agg(DISTINCT pollutant, ', ' ORDER BY pollutant) AS pollutants
    FROM {monitors} GROUP BY 1) m USING (station_id)
ORDER BY station_id"""
# The same stations in every year, as the number of stations and where they stand changed a lot. A year that a station
# lacks is on the line between the years around it, which is how the EPA does it.
TREND_SQL = f"""
WITH start AS (SELECT unnest([{", ".join(map(str, TREND_YEARS))}]) AS since),
complete AS (SELECT * FROM {{station_year}} WHERE is_complete AND is_whole),
span AS (SELECT since, max(year) AS newest FROM start, complete GROUP BY 1 HAVING min(year) <= since AND max(year) > since + 2),
panel AS (
    SELECT since, newest, pollutant, station_id FROM span JOIN complete ON year BETWEEN since AND newest
    GROUP BY ALL
    HAVING count(*) >= {TREND_SHARE} * (newest - since + 1) AND min(year) <= since + 2 AND max(year) >= newest - 2
), grid AS (
    SELECT p.since, p.pollutant, p.station_id, y.year, c.level, CASE WHEN c.level IS NOT NULL THEN y.year END AS had
    FROM panel p, LATERAL (SELECT unnest(range(p.since, p.newest + 1))::INT AS year) y
    LEFT JOIN complete c ON c.station_id = p.station_id AND c.pollutant = p.pollutant AND c.year = y.year
), around AS (
    SELECT *, last_value(level IGNORE NULLS) OVER before AS level_0, last_value(had IGNORE NULLS) OVER before AS year_0,
           first_value(level IGNORE NULLS) OVER after AS level_1, first_value(had IGNORE NULLS) OVER after AS year_1
    FROM grid
    WINDOW before AS (PARTITION BY since, pollutant, station_id ORDER BY year
                      ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW),
           after AS (PARTITION BY since, pollutant, station_id ORDER BY year
                     ROWS BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING)
), filled AS (
    SELECT since, pollutant, year,
           CASE WHEN level_0 IS NULL THEN level_1 WHEN level_1 IS NULL OR year_0 = year_1 THEN level_0
                ELSE level_0 + (level_1 - level_0) * (year - year_0) / (year_1 - year_0) END AS level
    FROM around
), means AS (SELECT since, pollutant, year, count(*) AS stations, avg(level) AS level, median(level) AS middle FROM filled GROUP BY 1, 2, 3)
SELECT pollutant, since::INT AS since, year, stations, round(level, 4) AS level,
       round(middle, 4) AS median_level,
       round(100 * (level / nullif(first_value(level) OVER (PARTITION BY pollutant, since ORDER BY year), 0) - 1), 1)
           AS change_pct
FROM means ORDER BY 1, 2, 3"""  # noqa: E501, S608
