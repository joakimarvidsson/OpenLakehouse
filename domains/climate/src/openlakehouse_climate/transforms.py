"""SQL of the climate pipeline. Degrees Celsius and millimeters; what is normal is the mean of 1991 to 2020, as the
weather services of the world agreed."""

from __future__ import annotations

from .source import FIGURES, MONTHS

NORMAL = (1991, 2020)
CENTURY = (1901, 2000)
TREND_SINCE = 1970
LONG_AGO = 1901  # a place with all years since then has a change since the last century

# Highest drought index of each, in order. The classes of the source's description
DROUGHTS = {
    "extreme drought": -4.0,
    "severe drought": -3.0,
    "moderate drought": -2.0,
    "mild drought": -1.0,
    "about normal": 1.0,
}
WETS = {"a little wet": 2.0, "moderately wet": 3.0, "very wet": 4.0, "extremely wet": None}
SOIL = [*DROUGHTS, *WETS]


def soil(index: str) -> str:
    dry = " ".join(
        f"WHEN {index} {'<' if limit > 0 else '<='} {limit} THEN '{name}'" for name, limit in DROUGHTS.items()
    )
    wet = " ".join(f"WHEN {index} < {limit} THEN '{name}'" for name, limit in WETS.items() if limit)
    return f"CASE WHEN {index} IS NULL THEN NULL {dry} {wet} ELSE 'extremely wet' END"


# A missing value is -99.9, -99.99 or, for rain, -9.99. A drought index goes no further than about 14.
_MISSING = {"precipitation": "< 0", "drought": "< -90"}
_LISTS = ", ".join(MONTHS)


def _long(figure: str) -> str:
    """One row for each month of the file, without months that are missing."""
    return (
        f"(SELECT place, year, n, value FROM (SELECT place, CAST(year AS INTEGER) AS year, "  # noqa: S608
        f"unnest(range(1, 13)) AS n, CAST(unnest([{_LISTS}]) AS DOUBLE) AS value FROM {figure}) "
        f"WHERE NOT value {_MISSING.get(figure, '< -90')})"
    )


_CELSIUS = "round(({}.value - 32) * 5 / 9, 2)"
MONTHS_SQL = f"""
SELECT {{keys}}, make_date(year, CAST(n AS INTEGER), 1) AS month, year,
    {_CELSIUS.format("m")} AS temperature_c, {_CELSIUS.format("h")} AS high_c, {_CELSIUS.format("l")} AS low_c,
    round(p.value * 25.4, 1) AS precipitation_mm, d.value AS drought_index,
    m.value NOT BETWEEN l.value AND h.value OR abs(m.value - (h.value + l.value) / 2) > 0.2 AS is_odd
FROM {_long("mean")} m
FULL JOIN {_long("high")} h USING (place, year, n)
FULL JOIN {_long("low")} l USING (place, year, n)
FULL JOIN {_long("precipitation")} p USING (place, year, n)
LEFT JOIN {_long("drought")} d USING (place, year, n)
{{places}}
ORDER BY month, {{order}}
"""  # noqa: S608
assert set(FIGURES) == {"mean", "high", "low", "precipitation", "drought"}

# What is normal for a place in each month of the year
NORMALS_SQL = f"""
SELECT {{key}}, month(month) AS n, avg(temperature_c) AS temperature, avg(precipitation_mm) AS precipitation
FROM {{months}} WHERE year BETWEEN {NORMAL[0]} AND {NORMAL[1]} GROUP BY ALL
"""  # noqa: S608

_PCT = "round(100 * {} / nullif({}, 0), 1)"
MONTH_SQL = f"""
SELECT {{keys}}, m.month, m.year, m.temperature_c, round(m.temperature_c - n.temperature, 2) AS warmer_by_c,
    m.high_c, m.low_c, m.precipitation_mm, {_PCT.format("m.precipitation_mm", "n.precipitation")} AS precipitation_pct,
    m.drought_index, {soil("m.drought_index")} AS soil
FROM {{months}} m JOIN {{normals}} n ON n.{{key}} = m.{{key}} AND n.n = month(m.month)
"""  # noqa: S608

# Of a year that is not over, the months until now are compared with the same months of other years.
YEAR_SQL = f"""
WITH y AS (
    SELECT {{keys}}, m.year, count(*) = 12 AS is_whole, count(*) AS months,
        round(avg(m.temperature_c), 2) AS temperature_c, round(avg(m.temperature_c - n.temperature), 2) AS warmer_by_c,
        round(avg(m.high_c), 2) AS high_c, round(avg(m.low_c), 2) AS low_c,
        round(sum(m.precipitation_mm), 1) AS precipitation_mm,
        {_PCT.format("sum(m.precipitation_mm)", "sum(n.precipitation)")} AS precipitation_pct,
        round(avg(m.drought_index), 2) AS drought_index,
        CASE WHEN count(m.drought_index) > 0 THEN count(*) FILTER (m.drought_index <= -3) END AS drought_months
    FROM {{months}} m JOIN {{normals}} n ON n.{{key}} = m.{{key}} AND n.n = month(m.month)
    GROUP BY ALL
)
SELECT *, CASE WHEN is_whole THEN rank() OVER (PARTITION BY {{key}}, is_whole ORDER BY temperature_c DESC) END
        AS warmest_rank,
    CASE WHEN is_whole THEN rank() OVER (PARTITION BY {{key}}, is_whole ORDER BY precipitation_mm DESC) END
        AS wettest_rank
FROM y
"""  # noqa: S608

COUNTY_SQL = f"""
WITH whole AS (SELECT * FROM {{years}} WHERE is_whole),
last AS (SELECT max(year) AS year FROM whole)
SELECT county_code, county, state_code, min(year) AS first_year, max(year) AS last_year,
    round(avg(temperature_c) FILTER (year BETWEEN {NORMAL[0]} AND {NORMAL[1]}), 2) AS normal_temperature_c,
    round(avg(precipitation_mm) FILTER (year BETWEEN {NORMAL[0]} AND {NORMAL[1]}), 1) AS normal_precipitation_mm,
    CASE WHEN min(year) <= {TREND_SINCE} THEN
        round(10 * regr_slope(temperature_c, year) FILTER (year >= {TREND_SINCE}), 3) END AS warming_c_per_decade,
    CASE WHEN min(year) <= {LONG_AGO} THEN round(avg(temperature_c) FILTER (year > (SELECT year FROM last) - 10)
        - avg(temperature_c) FILTER (year BETWEEN {CENTURY[0]} AND {CENTURY[1]}), 2) END AS warmer_than_last_century_c,
    CASE WHEN min(year) <= {LONG_AGO} THEN round(100 * avg(precipitation_mm)
        FILTER (year > (SELECT year FROM last) - 10) / avg(precipitation_mm)
        FILTER (year BETWEEN {CENTURY[0]} AND {CENTURY[1]}) - 100, 1) END
        AS wetter_than_last_century_pct,
    arg_max(year, temperature_c) AS warmest_year, max(temperature_c) AS warmest_year_c,
    arg_min(year, temperature_c) AS coldest_year, min(temperature_c) AS coldest_year_c,
    arg_max(year, precipitation_mm) AS wettest_year, max(precipitation_mm) AS wettest_year_mm,
    arg_min(year, precipitation_mm) AS driest_year, min(precipitation_mm) AS driest_year_mm
FROM whole GROUP BY county_code, county, state_code ORDER BY county_code
"""  # noqa: S608

# How much of the 48 states is dry, counted in counties
DRY_SQL = """
SELECT month, round(100.0 * count(*) FILTER (drought_index <= -3) / count(*), 1) AS dry_counties_pct
FROM {months} WHERE drought_index IS NOT NULL GROUP BY month
"""
