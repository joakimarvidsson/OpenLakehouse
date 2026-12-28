"""The figures of a country profile: where each comes from, and the SQL that works it out (ADR-0203).

Each query gives ``country_code`` (ISO, three letters), ``year`` and ``value``. Tables stand in it by the names of
``TABLES``. Surveys are not made every year, so the newest value of each country counts, if it is not too old."""

from __future__ import annotations

from typing import NamedTuple

NEEDED, COUNTRIES = "gld_countries.fct_country_year", "gld_countries.dim_country"
TABLES = {
    "world": NEEDED,
    "power": "gld_electricity.fct_country_year",
    "emissions": "gld_emissions.fct_area_year",
    "areas": "gld_emissions.dim_area",
    "credit": "gld_credit.fct_country_quarter",
    "rates": "gld_central_banks.fct_country_month",
    "houses": "gld_central_banks.fct_country_quarter",
    "holdings": "gld_foreign_holdings.fct_country_month",
    "ai": "gld_ai.fct_country_year",
    "violence": "gld_conflicts.fct_country_year",
    "refugees": "gld_refugees.fct_country_year",
    "matches": "gld_football.fct_team_match",
    "teams": "gld_football.dim_team",
    "ages": "gld_population.fct_area_year",
    "outlook": "gld_population.fct_area",
    "launched": "gld_space.fct_country_year",
    "in_space": "gld_space.fct_country",
}
OLDEST = 5  # years behind the newest value of any country


class Figure(NamedTuple):
    figure: str  # also the name of its column in the profile
    title: str
    topic: str
    unit: str
    better: str  # "high", "low" or "" where neither is
    tables: tuple[str, ...]  # The first has the values.
    query: str
    pipeline: str


def _world(figure: str, title: str, topic: str, unit: str, better: str = "", column: str = "") -> Figure:
    query = f"SELECT country_code, year, {column or figure} AS value FROM world"  # noqa: S608
    return Figure(figure, title, topic, unit, better, ("world",), query, "countries_medallion")


def _power(figure: str, title: str, unit: str, better: str) -> Figure:
    query = f"SELECT country_code, year, {figure} AS value FROM power"  # noqa: S608
    return Figure(figure, title, "energy", unit, better, ("power",), query, "electricity_medallion")


def _newest(table: str, column: str, day: str) -> str:
    """The last value of each year: these are rates and amounts of a day, not sums over a year."""
    return (
        f"SELECT country_code, year({day}) AS year, arg_max({column}, {day}) AS value "  # noqa: S608
        f"FROM {table} WHERE {column} IS NOT NULL GROUP BY ALL"
    )


def _debt(figure: str, title: str, column: str) -> Figure:
    query = _newest("credit", column, "quarter_end")
    return Figure(figure, title, "debt", "% of the economy", "", ("credit",), query, "credit_medallion")


_OF_GDP = "% of the economy"
_EMITTED = "FROM emissions JOIN areas USING (area_code) WHERE country_code IS NOT NULL"
_GROWTH = """
SELECT country_code, year, CASE WHEN count(gdp_growth_pct) OVER five = 5 THEN avg(gdp_growth_pct) OVER five END AS value
FROM world WINDOW five AS (PARTITION BY country_code ORDER BY year RANGE BETWEEN 4 PRECEDING AND CURRENT ROW)"""
_AI_MODELS = """
WITH last AS (SELECT max(year) AS year FROM ai WHERE is_complete)
SELECT country_code, last.year, sum(models)::DOUBLE AS value FROM ai, last
WHERE ai.year BETWEEN last.year - 2 AND last.year GROUP BY ALL"""

# A country without a row had no known event, so its value is zero and not unknown.
_KILLED = """
WITH killed AS (
    SELECT country_code, year, sum(deaths) AS deaths FROM violence WHERE NOT is_preliminary GROUP BY ALL
)
SELECT country_code, year, 100000 * coalesce(deaths, 0) / population AS value
FROM world LEFT JOIN killed USING (country_code, year)
WHERE population > 0 AND year BETWEEN 1989 AND (SELECT max(year) FROM killed)"""
# Of the end of a year: the newest figures can be those of June. A country without a row has nobody of the kind.
_FLED = """
SELECT country_code, year, 1000 * coalesce({column}, 0) / population AS value
FROM world LEFT JOIN refugees USING (country_code, year)
WHERE population > 0 AND year BETWEEN 1951 AND (SELECT max(year) FROM refugees WHERE is_complete)"""
# The strongest team, where a country has several, as the United Kingdom.
_FOOTBALL = """
SELECT country_code, year, max(rating) AS value FROM (
    SELECT t.country_code, m.team, m.year, arg_max(m.rating_after, (m.date, m.match_id)) AS rating
    FROM matches m JOIN teams t USING (team) WHERE t.place IS NOT NULL AND t.country_code IS NOT NULL GROUP BY ALL
) GROUP BY ALL"""
# Up to this year. The UN's estimates end some years before it, so the last values are its forecast for them.
_AGES = """
SELECT a.country_code, a.year, a.{column} AS value FROM ages a
WHERE a.country_code IS NOT NULL AND a.year <= (SELECT max(year_now) FROM outlook)"""
# Only estimates: a forecast of moves says little, above all after a war.
_MOVED = """
SELECT country_code, year, 1000 * net_migration / population AS value FROM ages
WHERE country_code IS NOT NULL AND NOT is_forecast AND population > 0"""
_OUTLOOK = """
SELECT country_code, year_now AS year, change_to_2050_pct AS value FROM outlook WHERE country_code IS NOT NULL"""
# A country that the catalogue does not name has none.
_SATELLITES = """
SELECT c.country_code, (SELECT max(this_year) FROM in_space) AS year, coalesce(s.active_satellites, 0) AS value
FROM countries c LEFT JOIN in_space s USING (country_code)"""
_LAUNCHES = """
SELECT c.country_code, y.year, coalesce(l.launches, 0) AS value
FROM countries c CROSS JOIN (SELECT DISTINCT year FROM launched WHERE year < (SELECT max(year) FROM launched)) y
LEFT JOIN launched l ON l.country_code = c.country_code AND l.year = y.year"""


def _people(figure: str, title: str, unit: str, tables: tuple[str, ...], query: str) -> Figure:
    return Figure(figure, title, "people", unit, "", tables, query, "population_medallion")


def _space(figure: str, title: str, unit: str, table: str, query: str) -> Figure:
    return Figure(figure, title, "technology", unit, "", (table,), query, "space_medallion")


FIGURES = (
    _world("population", "People", "people", "people"),
    _world("population_growth_pct", "People compared with a year before", "people", "%"),
    _world("urban_population_pct", "People who live in towns and cities", "people", "%"),
    _world("births_per_woman", "Children for each woman", "people", "children"),
    _world("life_expectancy_years", "Life expectancy at birth", "people", "years", "high"),
    _world("internet_users_pct", "People who use the internet", "people", "%", "high"),
    _world("gdp_usd", "Size of the economy", "economy", "USD"),
    _world(
        "gdp_per_person_ppp",
        "Output of the economy for each person, at the same prices everywhere",
        "economy",
        "international dollars",
        "high",
    ),
    Figure(
        "gdp_growth_5y_pct",
        "Growth of the economy, average of five years",
        "economy",
        "% a year",
        "high",
        ("world",),
        _GROWTH,
        "countries_medallion",
    ),
    _world("inflation_pct", "Rise of consumer prices in a year", "economy", "%", "low"),
    _world("unemployment_pct", "People without a job who look for one", "economy", "% of the workforce", "low"),
    _world("gini", "Inequality of incomes (Gini, 0 is the same for all)", "economy", "0 to 100", "low"),
    _world("exports_pct", "Exports", "economy", _OF_GDP),
    _world("health_spending_pct", "Spending on health", "spending", _OF_GDP),
    _world("education_spending_pct", "Spending of the government on education", "spending", _OF_GDP),
    _world("research_spending_pct", "Spending on research", "spending", _OF_GDP),
    _world("forest_pct", "Land covered by forest", "nature", "% of the land"),
    _debt("government_debt_pct", "Debt of the government", "government_pct_gdp"),
    _debt("household_debt_pct", "Debt of households", "households_pct_gdp"),
    _debt("company_debt_pct", "Debt of companies outside finance", "companies_pct_gdp"),
    Figure(
        "policy_rate_pct",
        "Interest rate of the central bank",
        "debt",
        "%",
        "",
        ("rates",),
        _newest("rates", "policy_rate_pct", "month"),
        "central_banks_medallion",
    ),
    Figure(
        "house_prices_change_pct",
        "House prices after inflation compared with a year before",
        "economy",
        "%",
        "",
        ("houses",),
        _newest("houses", "real_change_1y_pct", "quarter_end"),
        "central_banks_medallion",
    ),
    Figure(
        "us_treasuries_usd",
        "US government debt held in the country",
        "debt",
        "USD",
        "",
        ("holdings",),
        _newest("holdings", "treasuries_usd", "month_end"),
        "foreign_holdings_medallion",
    ),
    _power("clean_pct", "Electricity from clean sources", "%", "high"),
    _power("co2_g_per_kwh", "CO2 for each kilowatt hour of electricity", "grams", "low"),
    Figure(
        "co2_per_person_tonnes",
        "CO2 from fuels and cement for each person",
        "nature",
        "tonnes",
        "low",
        ("emissions", "areas"),
        f"SELECT country_code, year, co2_per_person_tonnes AS value {_EMITTED}",
        "emissions_medallion",
    ),
    Figure(
        "ai_models_3y",
        "AI models that its organizations published in the last three complete years",
        "technology",
        "models",
        "",
        ("ai",),
        _AI_MODELS,
        "ai_models_medallion",
    ),
    Figure(
        "violence_deaths_per_100k",
        "People killed in war and organized violence in the last full year, for each 100,000 people",
        "safety",
        "deaths",
        "low",
        ("violence", "world"),
        _KILLED,
        "conflicts_medallion",
    ),
    Figure(
        "fled_from_per_1000",
        "People who fled from the country and live abroad, for each 1,000 inhabitants",
        "safety",
        "people",
        "low",
        ("refugees", "world"),
        _FLED.format(column="fled_from"),
        "refugees_medallion",
    ),
    Figure(
        "hosted_per_1000",
        "People from elsewhere who found refuge in the country, for each 1,000 inhabitants",
        "people",
        "people",
        "",
        ("refugees", "world"),
        _FLED.format(column="hosted"),
        "refugees_medallion",
    ),
    Figure(
        "football_rating",
        "Strength of the men's national football team (Elo, 1500 is a new team)",
        "sport",
        "points",
        "",
        ("matches", "teams"),
        _FOOTBALL,
        "football_medallion",
    ),
    _people(
        "median_age_years",
        "Median age: half of the people are younger",
        "years",
        ("ages", "outlook"),
        _AGES.format(column="median_age"),
    ),
    _people(
        "aged_65_pct",
        "People of 65 or more",
        "% of all people",
        ("ages", "outlook"),
        _AGES.format(column="aged_65_pct"),
    ),
    _people(
        "net_migration_per_1000",
        "People who moved into the country in a year, without those who left, for each 1,000 inhabitants",
        "people",
        ("ages",),
        _MOVED,
    ),
    _people(
        "population_change_to_2050_pct",
        "People in 2050 compared with now, as the UN expects. Below zero: fewer",
        "%",
        ("outlook",),
        _OUTLOOK,
    ),
    _space("active_satellites", "Working satellites that belong to the country", "satellites", "in_space", _SATELLITES),
    _space(
        "rocket_launches", "Launches of rockets into orbit in the last full year", "launches", "launched", _LAUNCHES
    ),
)

# ``rank_in_world`` 1 is the highest value. ``countries`` has the countries without groups of them.
RANKED_SQL = """
WITH known AS (SELECT * FROM ({query}) JOIN (SELECT country_code FROM countries) USING (country_code)
               WHERE value IS NOT NULL AND isfinite(value)),
newest AS (
    SELECT country_code, max(year) AS year FROM known
    WHERE year >= (SELECT max(year) FROM known) - {oldest} GROUP BY 1
)
SELECT k.country_code, '{figure}' AS figure, k.year::INT AS year, k.value::DOUBLE AS value,
       b.value::DOUBLE AS value_5y_before,
       rank() OVER (ORDER BY k.value DESC)::INT AS rank_in_world, count(*) OVER ()::INT AS countries,
       round(100 * percent_rank() OVER (ORDER BY k.value), 1) AS percentile
FROM known k JOIN newest USING (country_code, year)
LEFT JOIN known b ON b.country_code = k.country_code AND b.year = k.year - 5"""
