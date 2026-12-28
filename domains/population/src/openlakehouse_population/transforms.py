"""The SQL of the population tables (ADR-0240). The files count people, births and deaths in thousands on July 1st."""

from __future__ import annotations

from .source import KINDS

_KIND = "CASE loctypename " + " ".join(f"WHEN '{code}' THEN '{kind}'" for code, kind in KINDS.items()) + " END"


def _people(column: str) -> str:
    return f"round(1000 * TRY_CAST({column} AS DOUBLE))::BIGINT"


# The files go to 2101 for the people of its first day. For that year there is nothing else.
AREA_YEAR_SILVER = f"""
SELECT locid::INT AS area_code, variant, time::INT AS year, {_people("tpopulation1july")} AS population,
       {_people("tpopulationmale1july")} AS men, {_people("tpopulationfemale1july")} AS women,
       TRY_CAST(popdensity AS DOUBLE) AS people_per_km2, TRY_CAST(medianagepop AS DOUBLE) AS median_age,
       {_people("births")} AS births, TRY_CAST(tfr AS DOUBLE) AS births_per_woman, {_people("deaths")} AS deaths,
       TRY_CAST(lex AS DOUBLE) AS life_expectancy, TRY_CAST(lexmale AS DOUBLE) AS life_expectancy_men,
       TRY_CAST(lexfemale AS DOUBLE) AS life_expectancy_women, TRY_CAST(imr AS DOUBLE) AS infant_deaths_per_1k,
       {_people("netmigrations")} AS net_migration
FROM indicators WHERE time::INT <= 2100"""
AGE_YEAR_SILVER = f"""
SELECT locid::INT AS area_code, time::INT AS year, agegrpstart::INT AS age_from, agegrp AS age_group,
       {_people("poptotal")} AS people, {_people("popmale")} AS men, {_people("popfemale")} AS women
FROM ages WHERE time::INT <= 2100"""

# A country has its subregion as parent, and that a region. For the five of Northern America the parent (918) is not in
# the files, and the region (905) is the same. The Americas hold two regions, so they are left out.
AREA_SQL = f"""
WITH given AS (
    SELECT DISTINCT locid::INT AS area_code, location AS area, {_KIND} AS kind, iso3_code AS country_code,
           CASE parentid WHEN '918' THEN 905 ELSE parentid::INT END AS parent
    FROM indicators WHERE variant = 'Medium'
)
SELECT a.area_code, a.area, a.kind, a.country_code,
       CASE WHEN a.kind = 'country' AND s.kind = 'subregion' THEN s.area WHEN a.kind = 'subregion' THEN a.area END
           AS subregion,
       CASE a.kind WHEN 'country' THEN coalesce(r.area, s.area) WHEN 'subregion' THEN s.area
                   WHEN 'region' THEN a.area END AS region
FROM given a LEFT JOIN given s ON s.area_code = a.parent AND s.kind IN ('region', 'subregion')
LEFT JOIN given r ON r.area_code = s.parent AND s.kind = 'subregion'
WHERE a.kind <> 'region' OR a.area_code NOT IN (SELECT parent FROM given WHERE kind = 'region')
ORDER BY 1"""

AGE_SQL = """
SELECT area_code, year, age_from, age_group, a.area, a.kind, a.country_code, year >= first_forecast AS is_forecast,
       people, men, women, round(100.0 * people / nullif(sum(people) OVER (PARTITION BY area_code, year), 0), 2) AS pct
FROM ages_typed JOIN dim_area a USING (area_code), edition ORDER BY 1, 2, 3"""

YEAR_SQL = """
WITH parts AS (
    SELECT area_code, year, sum(people) AS people, sum(people) FILTER (age_from < 15) AS children,
           sum(people) FILTER (age_from BETWEEN 15 AND 60) AS working, sum(people) FILTER (age_from >= 65) AS old
    FROM ages_typed GROUP BY ALL
),
sure AS (
    SELECT area_code, year, max(population) FILTER (variant = 'Lower 95 PI') AS population_low_95,
           max(population) FILTER (variant = 'Lower 80 PI') AS population_low_80,
           max(population) FILTER (variant = 'Upper 80 PI') AS population_high_80,
           max(population) FILTER (variant = 'Upper 95 PI') AS population_high_95
    FROM typed WHERE variant LIKE '% PI' GROUP BY ALL
)
SELECT t.area_code, t.year, a.area, a.kind, a.country_code, t.year >= first_forecast AS is_forecast, t.population,
       population_low_95, population_low_80, population_high_80, population_high_95,
       CASE WHEN a.kind = 'country' THEN rank() OVER (PARTITION BY t.year, a.kind ORDER BY t.population DESC) END::INT
           AS rank_in_world,
       round(100.0 * t.population / lag(t.population) OVER one - 100, 3) AS change_1y_pct, t.people_per_km2,
       t.births, t.deaths, t.births - t.deaths AS births_minus_deaths, t.net_migration, t.births_per_woman,
       t.life_expectancy, t.life_expectancy_men, t.life_expectancy_women, t.infant_deaths_per_1k, t.median_age,
       round(100.0 * p.children / p.people, 2) AS aged_under_15_pct,
       round(100.0 * p.working / p.people, 2) AS aged_15_to_64_pct,
       round(100.0 * p.old / p.people, 2) AS aged_65_pct,
       round(100.0 * p.old / nullif(p.working, 0), 1) AS old_for_100_of_working_age
FROM typed t JOIN dim_area a USING (area_code) LEFT JOIN parts p USING (area_code, year)
LEFT JOIN sure USING (area_code, year), edition
WHERE t.variant = 'Medium' WINDOW one AS (PARTITION BY t.area_code ORDER BY t.year) ORDER BY 1, 2"""

SCENARIO_SQL = """
SELECT area_code, CASE variant WHEN 'Medium' THEN 'most likely' WHEN 'High' THEN 'more births'
           WHEN 'Low' THEN 'fewer births' WHEN 'Constant fertility' THEN 'births per woman stay'
           ELSE 'no migration' END AS scenario,
       year, a.area, a.kind, a.country_code, population, births_per_woman, median_age
FROM typed JOIN dim_area a USING (area_code), edition
WHERE variant NOT LIKE '% PI' AND year >= first_forecast ORDER BY 1, 2, 3"""

SUMMARY_SQL = """
WITH ends AS (  -- the last year in which more are born than die
    SELECT area_code, max(year) FILTER (births > deaths) AS last_growth FROM fct_area_year GROUP BY 1
)
SELECT n.area_code, n.area, n.kind, n.country_code, d.region, n.year AS year_now, n.population AS population_now,
       n.rank_in_world AS rank_now, a.population AS population_1950, h.population AS population_2050,
       h.population_low_95 AS population_2050_low_95, h.population_high_95 AS population_2050_high_95,
       h.rank_in_world AS rank_2050, e.population AS population_2100,
       e.population_low_95 AS population_2100_low_95, e.population_high_95 AS population_2100_high_95,
       round(100.0 * h.population / n.population - 100, 1) AS change_to_2050_pct,
       round(100.0 * e.population / n.population - 100, 1) AS change_to_2100_pct,
       m.year AS peak_year, m.population AS peak_population, m.year < n.year AS is_past_peak,
       CASE WHEN last_growth IS NULL THEN 1950 WHEN last_growth < 2100 THEN last_growth + 1 END
           AS more_deaths_than_births_from,
       n.births_per_woman, n.life_expectancy, n.median_age, h.median_age AS median_age_2050, n.aged_65_pct,
       h.aged_65_pct AS aged_65_pct_2050
FROM fct_area_year n JOIN dim_area d USING (area_code)
JOIN fct_area_year a ON a.area_code = n.area_code AND a.year = 1950
JOIN fct_area_year h ON h.area_code = n.area_code AND h.year = 2050
JOIN fct_area_year e ON e.area_code = n.area_code AND e.year = 2100
JOIN (SELECT area_code, year, population FROM fct_area_year
      QUALIFY row_number() OVER (PARTITION BY area_code ORDER BY population DESC, year) = 1) m
    ON m.area_code = n.area_code
JOIN ends ON ends.area_code = n.area_code
WHERE n.year = {now} ORDER BY 1"""
