"""The figures of a state profile: where each comes from, and the SQL that works it out for a US state.

Each query reads the views in ``tables`` (see ``TABLES``) and gives ``state_code``, ``year`` and ``value``. The pipeline
takes the newest year in which most states have one, so that a rank never compares two years."""

from __future__ import annotations

from collections.abc import Callable
from typing import NamedTuple

ROAD_YEARS, STORM_YEARS, HOME_YEARS = 5, 10, 5  # One year varies by chance in a small state.
CLIMATE_YEARS = 10  # The weather of one year is not the climate.

TABLES = {
    "people": "gld_us_counties.fct_state_year",
    "households": "gld_households.fct_state_year",
    "business": "gld_business.fct_state_year",
    "homes": "gld_homes.fct_state_year",
    "moves": "gld_moves.fct_state_year",
    "air": "gld_air.fct_state_year",
    "roads": "gld_roads.fct_state_year",
    "storms": "gld_hazards.fct_storm_month",
    "medicare": "gld_medicare.fct_state_year",
    "measures": "gld_health.fct_state_measure",
    "death_rates": "gld_health.fct_state_death_rate",
    "climate": "gld_climate.fct_state_year",
}
NEEDED = TABLES["people"]


class Figure(NamedTuple):
    figure: str  # also the name of its column in the profile
    title: str
    topic: str
    unit: str
    better: str  # "high", "low" or "" where neither is
    tables: tuple[str, ...]  # the first is the one to name
    query: str
    pipeline: str


def _simple(source: str, pipeline: str) -> Callable[..., Figure]:
    """Figures that are a column of a table with one row for each state and year."""

    def figure(column: str, title: str, topic: str, unit: str, better: str = "", name: str = "") -> Figure:
        query = f"SELECT state_code, year, {column} AS value FROM {source}"  # noqa: S608
        return Figure(name or column, title, topic, unit, better, (source,), query, pipeline)

    return figure


def _measure(name: str, title: str, column: str, better: str = "low") -> Figure:
    query = f"SELECT state_code, year, pct AS value FROM measures WHERE measure = '{name}'"  # noqa: S608
    return Figure(column, title, "health", "% of adults", better, ("measures",), query, "health_medallion")


def _death_rate(cause: str, title: str, column: str, topic: str) -> Figure:
    query = (
        "SELECT state_code, year(quarter_end) AS year, arg_max(adjusted_rate, quarter_end) AS value "
        f"FROM death_rates WHERE cause = '{cause}' GROUP BY ALL"  # noqa: S608
    )
    unit = "deaths per 100,000 people"
    return Figure(column, title, topic, unit, "low", ("death_rates",), query, "health_medallion")


def _climate(column: str, name: str, title: str, unit: str) -> Figure:
    query = f"""
SELECT state_code, year, avg({column}) OVER ten AS value FROM climate WHERE is_whole AND {column} IS NOT NULL
WINDOW ten AS (PARTITION BY state_code ORDER BY year RANGE BETWEEN {CLIMATE_YEARS - 1} PRECEDING AND CURRENT ROW)
QUALIFY count(*) OVER ten = {CLIMATE_YEARS}"""  # noqa: S608
    return Figure(name, title, "climate", unit, "", ("climate",), query, "climate_medallion")


def _for_each_person(what: str, rows: str, years: int, times: float) -> str:
    """The sum of some years for each person who lives there in the last one. ``rows`` has ``year`` and ``what``."""
    return f"""
WITH facts AS ({rows}),
sums AS (SELECT state_code, year, sum({what}) OVER span AS total, count(*) OVER span AS years FROM facts
         WINDOW span AS (PARTITION BY state_code ORDER BY year RANGE BETWEEN {years - 1} PRECEDING AND CURRENT ROW))
SELECT state_code, year, {times} * total / nullif(population, 0) AS value
FROM sums JOIN people USING (state_code, year) WHERE years = {years}"""  # noqa: S608


_people = _simple("people", "us_counties_medallion")
_household = _simple("households", "households_medallion")
_job = _simple("business", "businesses_medallion")

FIGURES: tuple[Figure, ...] = (
    _people("population", "People", "people", "people"),
    _people("population_change_pct", "People compared with a year before", "people", "%"),
    _household("median_age", "Age of the person in the middle", "people", "years"),
    _household("born_abroad_pct", "People born abroad", "people", "% of people"),
    _household("degree_pct", "Adults from 25 with a bachelor's degree or more", "people", "% of adults", "high"),
    Figure(
        "moves_net_pct",
        "People won by moves within the USA in a year. Below zero: more left",
        "people",
        "% of people",
        "",
        ("moves",),
        "SELECT state_code, year, net_pct AS value FROM moves",
        "moves_medallion",
    ),
    _people("income_per_person_usd", "Income per person", "money", "USD", "high"),
    _household("household_income_usd", "Income of the household in the middle", "money", "USD", "high"),
    _household("poor_pct", "People in poverty", "money", "% of people", "low"),
    _household("income_inequality_gini", "Inequality of incomes (Gini), 0 is the same for all", "money", "0 to 1"),
    _people("gdp_per_person_usd", "Output of the economy for each person who lives there", "money", "USD", "high"),
    _household("unemployed_pct", "Unemployed", "work", "% of the labor force", "low"),
    _job("pay_per_employee_usd", "Pay of a job in a year, before tax", "work", "USD", "high"),
    Figure(
        "jobs_change_5y_pct",
        "Jobs in businesses compared with five years before",
        "work",
        "%",
        "",
        ("business",),
        "SELECT n.state_code, n.year, 100.0 * n.employees / nullif(b.employees, 0) - 100 AS value "
        "FROM business n JOIN business b ON b.state_code = n.state_code AND b.year = n.year - 5",
        "businesses_medallion",
    ),
    _household("commute_minutes", "Way to work", "work", "minutes", "low"),
    _household("work_from_home_pct", "Workers who work from home", "work", "% of workers"),
    _household("rent_usd", "Rent with utilities of the rented home in the middle", "homes", "USD a month"),
    _household("rent_of_income_pct", "Rent as a share of the income of those who rent", "homes", "%", "low"),
    _household("home_value_usd", "Value of the owned home in the middle", "homes", "USD"),
    _household("renting_pct", "Homes that are rented", "homes", "% of homes"),
    Figure(
        "new_homes_per_1k_people",
        f"New homes with a building permit in {HOME_YEARS} years for 1,000 people",
        "homes",
        "homes",
        "",
        ("homes", "people"),
        _for_each_person("homes", "SELECT state_code, year, homes FROM homes", HOME_YEARS, 1000),
        "homes_medallion",
    ),
    _household("no_health_insurance_pct", "People without health insurance", "health", "% of people", "low"),
    _measure("poor_health", "Adults who say that their health is fair or poor, ages made alike", "poor_health_pct"),
    _measure("obesity", "Adults who are obese, ages made alike", "obesity_pct"),
    _measure("smoking", "Adults who smoke, ages made alike", "smoking_pct"),
    _death_rate("Drug overdose", "Deaths by overdose in a year, ages made alike", "overdose_deaths_per_100k", "health"),
    _death_rate("Suicide", "Suicides in a year, ages made alike", "suicides_per_100k", "health"),
    Figure(
        "medicare_per_person_usd",
        "What Medicare pays for a person's care, as if prices were the same everywhere",
        "health",
        "USD",
        "",
        ("medicare",),
        "SELECT state_code, year, per_person_same_price_usd AS value FROM medicare WHERE age_group = 'All'",
        "medicare_medallion",
    ),
    Figure(
        "unhealthy_air_pct",
        "Days with unhealthy air for some people or everybody",
        "health",
        "% of days",
        "low",
        ("air",),
        "SELECT state_code, year, unhealthy_pct AS value FROM air WHERE is_whole",
        "air_medallion",
    ),
    _death_rate("Homicide", "Homicides in a year, ages made alike", "homicides_per_100k", "safety"),
    Figure(
        "road_deaths_per_100k",
        f"Road deaths in {ROAD_YEARS} years for 100,000 people and a year",
        "safety",
        "deaths",
        "low",
        ("roads", "people"),
        _for_each_person("deaths", "SELECT state_code, year, deaths FROM roads", ROAD_YEARS, 100_000 / ROAD_YEARS),
        "roads_medallion",
    ),
    Figure(
        "storm_damage_per_person_usd",
        f"Damage by storms in {STORM_YEARS} years for each person, as local offices estimated it",
        "safety",
        "USD",
        "low",
        ("storms", "people"),
        _for_each_person(
            "damage",
            # Only years with reports to their end
            "SELECT state_code, year(month_end) AS year, sum(coalesce(damage_usd, 0)) AS damage FROM storms "
            "WHERE year(month_end) < (SELECT year(max(month_end) + 1) FROM storms) GROUP BY ALL",
            STORM_YEARS,
            1,
        ),
        "hazards_medallion",
    ),
    _climate("temperature_c", "temperature_c", f"Temperature, mean of {CLIMATE_YEARS} years", "°C"),
    _climate(
        "precipitation_mm", "precipitation_mm", f"Rain and melted snow in a year, mean of {CLIMATE_YEARS} years", "mm"
    ),
)

# The newest year in which about as many states have a figure as in the best of the last years, with the figure of
# five years before, and the share of states that have less.
RANKED_SQL = """
WITH known AS (SELECT q.* FROM ({query}) q JOIN states USING (state_code) WHERE value IS NOT NULL AND isfinite(value)),
sizes AS (SELECT year, count(*) AS states FROM known GROUP BY 1),
newest AS (
    SELECT max(year) AS year FROM sizes
    WHERE states >= 0.8 * (SELECT max(states) FROM sizes WHERE year > (SELECT max(year) - 4 FROM sizes))
)
SELECT k.state_code, '{figure}' AS figure, k.year::INT AS year, k.value::DOUBLE AS value,
       b.value::DOUBLE AS value_5y_before,
       rank() OVER (ORDER BY k.value DESC)::INT AS rank_in_usa, count(*) OVER ()::INT AS states,
       round(100 * percent_rank() OVER (ORDER BY k.value), 1) AS percentile
FROM known k JOIN newest USING (year) LEFT JOIN known b ON b.state_code = k.state_code AND b.year = k.year - 5"""
