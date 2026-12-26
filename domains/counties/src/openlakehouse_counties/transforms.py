"""The SQL of the counties pipeline, for DuckDB. Kept apart from the steps, so that tests can run it alone."""

from __future__ import annotations

# What the agencies write where they have no figure
_NO_FIGURE = "('', '.', '(NA)', '(NM)', '(D)', '(L)')"

# ``batch`` has the newest edition of each source, ``states`` the numbers of the states. The BEA's own regions, such as
# "Far West", stay in Bronze: they are not those of the Census Bureau, which the other tables have.
SILVER_SQL = f"""
SELECT b.source, b.place_code, b.measure, try_cast(b.year AS INTEGER) AS year, try_cast(b.value AS DOUBLE) AS value,
       CASE WHEN b.place_code = '00000' THEN 'country' WHEN b.place_code LIKE '__000' THEN 'state' ELSE 'county'
       END AS level,
       s.state_code, b.place_name, b.value AS raw_value, b.year AS raw_year, b._batch_id, b._ingested_at,
       CASE
           WHEN NOT regexp_full_match(b.place_code, '\\d{{5}}') THEN 'unknown place'
           WHEN b.place_code <> '00000' AND s.state_code IS NULL THEN 'unknown state'
           WHEN coalesce(try_cast(b.year AS INTEGER), 0) NOT BETWEEN 1900 AND 2100 THEN 'unreadable year'
           WHEN NOT coalesce(isfinite(try_cast(b.value AS DOUBLE)), false) THEN 'not a number'
           WHEN try_cast(b.value AS DOUBLE) < 0 AND b.measure NOT LIKE 'moved_%' THEN 'impossible figure'
       END AS reason
FROM batch b LEFT JOIN states s ON s.number = left(b.place_code, 2)
WHERE b.value NOT IN {_NO_FIGURE} AND NOT (b.source LIKE 'bea%' AND b.place_code LIKE '9_000')
"""

# The BEA writes "Autauga, AL*", the Census Bureau "Autauga County", the FHFA "Autauga". The first that has the county
# gives its name.
PLACES_SQL = r"""
SELECT place_code AS county_code,
       arg_min(regexp_replace(place_name, ',? *(DC|[A-Z]{2})?\*?$', ''),
               CASE WHEN source LIKE 'bea%' THEN 1 WHEN source = 'census' THEN 2 ELSE 3 END) AS county_name,
       any_value(state_code) AS state_code, any_value(_batch_id) AS _batch_id, max(_ingested_at) AS _ingested_at
FROM sorted WHERE reason IS NULL AND level = 'county' GROUP BY 1
"""

# One row for each area and year. Counties that the BEA only gives together are added up here (``parts``).
WIDE_SQL = """
WITH o AS (
    SELECT coalesce(p.whole, o.place_code) AS code, o.place_code, o.level, o.measure, o.year, o.value,
           p.whole IS NULL OR p.is_largest AS is_main
    FROM observations o LEFT JOIN parts p ON p.part = o.place_code
),
w AS (
    SELECT level, code, year,
           sum(value) FILTER (measure = 'population') AS bea_population,
           sum(value) FILTER (measure = 'census_population') AS census_population,
           1000 * sum(value) FILTER (measure = 'income_thousand_usd') AS income_usd,
           sum(value) FILTER (measure = 'income_per_person_usd') AS income_per_person_usd,
           1000 * sum(value) FILTER (measure = 'gdp_thousand_usd') AS gdp_usd,
           1000 * sum(value) FILTER (measure = 'real_gdp_thousand_usd') AS real_gdp_usd,
           sum(value) FILTER (measure = 'births') AS births, sum(value) FILTER (measure = 'deaths') AS deaths,
           sum(value) FILTER (measure = 'moved_from_abroad') AS moved_from_abroad,
           sum(value) FILTER (measure = 'moved_within_usa') AS moved_within_usa,
           max(value) FILTER (measure = 'house_price_index' AND is_main) AS index_value
    FROM o GROUP BY ALL
),
since AS (SELECT min(year) AS first, min(year) FILTER (births IS NOT NULL) AS births FROM w
          WHERE census_population IS NOT NULL)
SELECT w.* EXCLUDE (births, deaths, moved_from_abroad, moved_within_usa),
       -- The Census Bureau corrects all years since the last census every spring, and the BEA follows in November
       CASE WHEN w.year >= since.first THEN w.census_population ELSE w.bea_population END AS population,
       -- The first year has only the three months from the census in April to July
       CASE WHEN w.year > since.births THEN w.births END AS births,
       CASE WHEN w.year > since.births THEN w.deaths END AS deaths,
       CASE WHEN w.year > since.births THEN w.moved_from_abroad END AS moved_from_abroad,
       CASE WHEN w.year > since.births THEN w.moved_within_usa END AS moved_within_usa
FROM w, since
"""

_FIGURES = """
       w.population::BIGINT AS population,
       round(100 * (w.population / y.population - 1), 2) AS population_change_pct,
       w.births::BIGINT AS births, w.deaths::BIGINT AS deaths, w.moved_from_abroad::BIGINT AS moved_from_abroad,
       w.moved_within_usa::BIGINT AS moved_within_usa,
       w.income_usd, w.income_per_person_usd,
       round(100 * w.income_per_person_usd / usa.income_per_person_usd, 1) AS income_vs_usa_pct,
       w.gdp_usd, round(w.gdp_usd / w.bea_population) AS gdp_per_person_usd,
       round(100 * (w.real_gdp_usd / nullif(y.real_gdp_usd, 0) - 1), 2) AS real_gdp_change_pct
"""
_FROM = """
FROM wide w
LEFT JOIN wide y ON y.level = w.level AND y.code = w.code AND y.year = w.year - 1
LEFT JOIN wide usa ON usa.level = 'country' AND usa.year = w.year
"""

COUNTY_SQL = f"""
SELECT w.code AS county_code, w.year, s.state_code, {_FIGURES},
       round(100 * w.index_value / b.index_value, 2) AS house_price_index,
       round(100 * (w.index_value / y.index_value - 1), 2) AS house_price_change_pct,
       round(100 * (w.index_value / f.index_value - 1), 2) AS house_price_change_5y_pct
{_FROM}
LEFT JOIN wide b ON b.level = 'county' AND b.code = w.code AND b.year = 2000
LEFT JOIN wide f ON f.level = 'county' AND f.code = w.code AND f.year = w.year - 5
JOIN states s ON s.number = left(w.code, 2)
WHERE w.level = 'county'
"""

STATE_SQL = f"""
SELECT s.state_code, w.year, {_FIGURES} {_FROM}
JOIN states s ON s.number = left(w.code, 2) WHERE w.level = 'state'
"""

DIM_COUNTY_SQL = """
WITH years AS (
    SELECT county_code, min(year) AS first_year, max(year) AS last_year, arg_max(population, year) AS population
    FROM counties WHERE population IS NOT NULL OR income_usd IS NOT NULL GROUP BY 1
)
SELECT p.county_code, p.county_name || ', ' || s.state AS place, p.county_name,
       CASE WHEN r.part IS NOT NULL THEN 'part'
            WHEN p.county_code IN (SELECT whole FROM parts) THEN 'combined' ELSE 'county' END AS kind,
       coalesce(r.whole, p.county_code) AS area_code,
       p.state_code, s.state, s.region, s.division,
       coalesce(y.last_year = (SELECT max(last_year) FROM years), false) AS is_current,
       y.population, y.first_year, y.last_year
FROM places p JOIN states s USING (state_code)
LEFT JOIN parts r ON r.part = p.county_code
LEFT JOIN years y ON y.county_code = coalesce(r.whole, p.county_code)
"""

# The counties of a state have to add up to the state, and the states to the country. Each is a figure of the agency.
CHECKS_SQL = """
WITH sums AS (
    SELECT c.state_code, c.year, sum(c.population) AS people, sum(c.income_usd) AS income, sum(c.gdp_usd) AS gdp
    FROM counties c GROUP BY ALL
),
off AS (
    SELECT coalesce(abs(s.people / t.population - 1) > 0.001, true)
           OR coalesce(abs(s.income / t.income_usd - 1) > 0.001, false)
           OR coalesce(abs(s.gdp / t.gdp_usd - 1) > 0.005, false) AS is_off
    FROM states_by_year t LEFT JOIN sums s USING (state_code, year)
),
country AS (
    SELECT w.year, abs(sum(t.population) / any_value(w.population) - 1) > 0.001
           OR coalesce(abs(sum(t.income_usd) / any_value(w.income_usd) - 1) > 0.002, false) AS is_off
    FROM wide w JOIN states_by_year t USING (year) WHERE w.level = 'country' GROUP BY 1
),
newest AS (SELECT max(year) AS year FROM counties WHERE income_usd IS NOT NULL)
SELECT (SELECT count(*) FROM off), (SELECT count(*) FROM off WHERE is_off),
       (SELECT count(*) FROM country WHERE is_off),
       (SELECT count(*) FROM counties JOIN newest USING (year) WHERE income_usd IS NOT NULL),
       (SELECT count(*) FROM states_by_year JOIN newest USING (year) WHERE income_usd IS NOT NULL)
"""
