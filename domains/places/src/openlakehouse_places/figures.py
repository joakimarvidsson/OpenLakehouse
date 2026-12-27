"""The figures of a county profile: where each comes from, and the SQL that works it out for an area.

An *area* is a county as the Bureau of Economic Analysis counts it: a few small counties of Virginia and Hawaii are
together, because income is only told for both. ``areas`` has ``county_code``, ``area_code`` and ``people`` of today.
Each query gives ``area_code``, ``year`` and ``value``. The pipeline takes the newest year in which most have one."""

from __future__ import annotations

from typing import NamedTuple

ROAD_YEARS, STORM_YEARS = 5, 10  # Deaths and damage of one year vary by chance in a small county.
HOME_YEARS = 5  # One large building makes the year of a small county.
CLIMATE_YEARS = 10  # The weather of one year is not the climate.
MOST_OF_A_YEAR = 180  # days with a reading


class Figure(NamedTuple):
    figure: str  # also the name of its column in the profile
    title: str
    topic: str
    unit: str
    better: str  # "high", "low" or "" where neither is
    table: str
    query: str
    pipeline: str
    only: str = "true"  # rows of the table that are needed
    guide: str = ""  # what people call high or low, where the number does not say it


_COUNTIES, _MOVES, _INCOMES, _AIR, _ROADS, _MEDICARE, _STORMS, _HEALTH, _MONTHS, _YEARS, _JOBS, _HOMES = (
    "gld_us_counties.fct_county_year",
    "gld_moves.fct_county_year",
    "gld_moves.fct_county_income_year",
    "gld_air.fct_county_year",
    "gld_roads.fct_county_year",
    "gld_medicare.fct_county_year",
    "gld_hazards.fct_storm_month",
    "gld_health.fct_county_measure",
    "gld_climate.fct_county_month",
    "gld_climate.fct_county_year",
    "gld_business.fct_county_year",
    "gld_homes.fct_county_year",
)
_OF_AREA = "FROM source JOIN areas USING (county_code)"


def _as_it_is(column: str) -> str:
    return f"SELECT county_code AS area_code, year, {column}::DOUBLE AS value FROM source"  # noqa: S608


def _share(measure: str) -> str:
    return (
        "SELECT area_code, max(year) AS year, sum(pct * people) / sum(people) AS value "
        f"FROM source JOIN areas USING (county_code) WHERE measure = '{measure}' GROUP BY 1"  # noqa: S608
    )


def _climate(column: str) -> str:
    """The mean of ten years, for each year that has them. The rows are one for each county and year."""
    return f"""
WITH yearly AS (SELECT area_code, year, avg({column}) AS measured {_OF_AREA} WHERE {column} IS NOT NULL GROUP BY ALL)
SELECT area_code, year, avg(measured) OVER ten AS value FROM yearly
WINDOW ten AS (PARTITION BY area_code ORDER BY year RANGE BETWEEN {CLIMATE_YEARS - 1} PRECEDING AND CURRENT ROW)
QUALIFY count(*) OVER ten = {CLIMATE_YEARS}"""  # noqa: S608


def _for_each_person(what: str, rows: str, years: int, last_year: str, times: float) -> str:
    """The sum of some years for each person. A county that the source knows, without a row in these years, has zero."""
    return f"""
WITH facts AS ({rows}), last AS ({last_year}),
known AS (SELECT area_code, any_value(people) AS people FROM facts JOIN areas USING (county_code) GROUP BY 1),
sums AS (
    SELECT area_code, sum({what}) AS total FROM facts JOIN areas USING (county_code), last
    WHERE facts.year BETWEEN last.year - {years - 1} AND last.year GROUP BY 1
)
SELECT area_code, last.year, {times} * coalesce(total, 0) / nullif(people, 0) AS value
FROM known LEFT JOIN sums USING (area_code), last"""  # noqa: S608


FIGURES = (
    Figure("population", "People", "people", "people", "", _COUNTIES, _as_it_is("population"), "us_counties_medallion"),
    Figure(
        "population_change_pct",
        "People compared with a year before",
        "people",
        "%",
        "",
        _COUNTIES,
        _as_it_is("population_change_pct"),
        "us_counties_medallion",
    ),
    Figure(
        "income_per_person_usd",
        "Income per person",
        "money",
        "USD",
        "high",
        _COUNTIES,
        _as_it_is("income_per_person_usd"),
        "us_counties_medallion",
    ),
    Figure(
        "gdp_per_person_usd",
        "Output of the economy for each person who lives there",
        "money",
        "USD",
        "high",
        _COUNTIES,
        _as_it_is("gdp_per_person_usd"),
        "us_counties_medallion",
    ),
    Figure(
        "house_price_change_5y_pct",
        "House prices compared with five years before",
        "money",
        "%",
        "",
        _COUNTIES,
        _as_it_is("house_price_change_5y_pct"),
        "us_counties_medallion",
    ),
    Figure(
        "high_income_pct",
        "Tax returns with 200,000 USD or more",
        "money",
        "%",
        "",
        _INCOMES,
        f"SELECT area_code, year, 100.0 * sum(returns_from_200k) / nullif(sum(returns), 0) AS value {_OF_AREA} "
        "GROUP BY ALL",
        "moves_medallion",
    ),
    Figure(
        "pay_per_employee_usd",
        "Pay of a job in a year, before tax",
        "money",
        "USD",
        "high",
        _JOBS,
        f"SELECT area_code, year, sum(payroll_usd) / nullif(sum(employees), 0) AS value {_OF_AREA} GROUP BY ALL",
        "businesses_medallion",
    ),
    Figure(
        "jobs_change_5y_pct",
        "Jobs in businesses compared with five years before",
        "money",
        "%",
        "",
        _JOBS,
        "WITH jobs AS (SELECT area_code, year, sum(employees) AS jobs "
        f"{_OF_AREA} GROUP BY ALL HAVING count(*) = count(employees)) "
        "SELECT n.area_code, n.year, 100.0 * n.jobs / nullif(b.jobs, 0) - 100 AS value "
        "FROM jobs n JOIN jobs b ON b.area_code = n.area_code AND b.year = n.year - 5",
        "businesses_medallion",
    ),
    Figure(
        "new_homes_per_1k_people",
        f"New homes with a building permit in {HOME_YEARS} years for 1,000 people",
        "people",
        "homes",
        "",
        _HOMES,
        _for_each_person(
            "homes",
            "SELECT county_code, year, homes FROM source",
            HOME_YEARS,
            "SELECT max(year) AS year FROM source",
            1000,
        ),
        "homes_medallion",
    ),
    Figure(
        "moves_net_pct",
        "People won by moves within the USA in a year. Below zero: more left",
        "people",
        "% of people",
        "",
        _MOVES,
        "SELECT area_code, year, 100.0 * sum(net_people) / nullif(sum(stayed_people + left_people), 0) AS value "
        f"{_OF_AREA} GROUP BY ALL",
        "moves_medallion",
    ),
    Figure(
        "unhealthy_air_pct",
        "Days with unhealthy air for some people or everybody",
        "health",
        "% of days",
        "low",
        _AIR,
        f"SELECT area_code, year, 100.0 * sum(unhealthy_days) / sum(days) AS value {_OF_AREA} "
        f"WHERE is_whole AND days >= {MOST_OF_A_YEAR} GROUP BY ALL",
        "air_medallion",
    ),
    Figure(
        "road_deaths_per_100k",
        f"Road deaths in {ROAD_YEARS} years for 100,000 people and a year",
        "safety",
        "deaths",
        "low",
        _ROADS,
        _for_each_person(
            "deaths",
            "SELECT county_code, year, deaths FROM source",
            ROAD_YEARS,
            "SELECT max(year) AS year FROM source",
            100_000 / ROAD_YEARS,
        ),
        "roads_medallion",
    ),
    Figure(
        "storm_damage_per_person_usd",
        f"Damage by storms in {STORM_YEARS} years for each person, as local offices estimated it",
        "safety",
        "USD",
        "low",
        _STORMS,
        _for_each_person(
            "damage",
            "SELECT place_code AS county_code, year(month_end) AS year, coalesce(damage_usd, 0) AS damage FROM source",
            STORM_YEARS,
            # The last year with reports to its end
            "SELECT year(max(month_end) + 1) - 1 AS year FROM source",
            1,
        ),
        "hazards_medallion",
    ),
    Figure(
        "medicare_per_person_usd",
        "What Medicare pays for a person's care, as if prices were the same everywhere",
        "health",
        "USD",
        "",
        _MEDICARE,
        "SELECT area_code, year, "
        "sum(per_person_same_price_usd * people_original) FILTER (per_person_same_price_usd > 0) "
        f"/ sum(people_original) FILTER (per_person_same_price_usd > 0) AS value {_OF_AREA} GROUP BY ALL",
        "medicare_medallion",
    ),
    Figure(
        "poor_health_pct",
        "Adults who say that their health is fair or poor, as if ages were the same everywhere",
        "health",
        "% of adults",
        "low",
        _HEALTH,
        _share("poor_health"),
        "health_medallion",
    ),
    Figure(
        "uninsured_pct",
        "Adults aged 18 to 64 without health insurance",
        "health",
        "% of adults",
        "low",
        _HEALTH,
        _share("uninsured"),
        "health_medallion",
    ),
    Figure(
        "july_high_c",
        f"Highest temperature of a day in July, mean of {CLIMATE_YEARS} years",
        "climate",
        "°C",
        "",
        _MONTHS,
        _climate("high_c"),
        "climate_medallion",
        "month(month) = 7",
        "As a guide: below 28 is a mild summer, above 33 a hot one",
    ),
    Figure(
        "january_low_c",
        f"Lowest temperature of a day in January, mean of {CLIMATE_YEARS} years",
        "climate",
        "°C",
        "",
        _MONTHS,
        _climate("low_c"),
        "climate_medallion",
        "month(month) = 1",
        "As a guide: above 3 is a mild winter, below -10 a harsh one",
    ),
    Figure(
        "precipitation_mm",
        f"Rain and melted snow in a year, mean of {CLIMATE_YEARS} years",
        "climate",
        "mm",
        "",
        _YEARS,
        _climate("precipitation_mm"),
        "climate_medallion",
        "is_whole",
    ),
)
NEEDED = "gld_us_counties.dim_county"
PLACES = "gld_hazards.dim_place"  # has coordinates
AREAS_SQL = """
SELECT p.county_code, p.area_code, a.population AS people, a.place, a.county_name, a.state_code, a.region
FROM counties p JOIN counties a ON a.county_code = p.area_code WHERE p.is_current"""

# The newest year in which about as many areas have a figure as in the best of the last years, with the figure of five
# years before, and the share of areas that have less.
RANKED_SQL = """
WITH known AS (SELECT * FROM ({query}) WHERE value IS NOT NULL AND area_code IN (SELECT area_code FROM areas)),
sizes AS (SELECT year, count(*) AS areas FROM known GROUP BY 1),
newest AS (
    SELECT max(year) AS year FROM sizes
    WHERE areas >= 0.8 * (SELECT max(areas) FROM sizes WHERE year > (SELECT max(year) - 4 FROM sizes))
)
SELECT k.area_code AS county_code, '{figure}' AS figure, k.year, k.value, b.value AS value_5y_before,
       rank() OVER (ORDER BY k.value DESC)::INT AS rank_in_usa, count(*) OVER ()::INT AS counties,
       round(100 * percent_rank() OVER (ORDER BY k.value), 1) AS percentile
FROM known k JOIN newest USING (year) LEFT JOIN known b ON b.area_code = k.area_code AND b.year = k.year - 5"""
