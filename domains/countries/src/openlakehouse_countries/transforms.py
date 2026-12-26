"""The SQL of the countries pipeline, for DuckDB. Kept apart from the steps, so that tests can run it alone."""

from __future__ import annotations

from .indicators import INDICATORS

# The World Bank counts 79 groups, such as "World" and "Low income", among its countries.
DIM_COUNTRY_SQL = """
SELECT country_code, name AS country_name, iso2, region_code = 'NA' AS is_group,
       CASE WHEN region_code <> 'NA' THEN region END AS region,
       CASE WHEN region_code <> 'NA' THEN income_group END AS income_group,
       capital, try_cast(latitude AS DOUBLE) AS latitude, try_cast(longitude AS DOUBLE) AS longitude
FROM countries WHERE country_code IS NOT NULL
"""

# Some groups, such as "Low income", come with their code of two letters only.
SILVER_SQL = """
SELECT b.indicator_code, coalesce(c.country_code, b.country_code) AS country_code,
       try_cast(b.year AS BIGINT) AS year, try_cast(b.value AS DOUBLE) AS value,
       b.country, b.year AS raw_year, b.value AS raw_value, b._batch_id, b._ingested_at,
       CASE
           WHEN c.country_code IS NULL THEN 'unknown country'
           WHEN try_cast(b.year AS BIGINT) IS NULL THEN 'unreadable year'
           WHEN NOT coalesce(isfinite(try_cast(b.value AS DOUBLE)), false) THEN 'not a number'
           WHEN try_cast(b.value AS DOUBLE) NOT BETWEEN i.low AND i.high THEN 'impossible value'
           WHEN count(*) OVER (PARTITION BY b.indicator_code, c.country_code, b.year) > 1 THEN 'more than one value'
       END AS reason
FROM batch b JOIN indicators i USING (indicator_code)
LEFT JOIN dim_country c
  ON CASE WHEN b.country_code IS NULL THEN c.iso2 = b.iso2 ELSE c.country_code = b.country_code END
"""

DIM_INDICATOR_SQL = """
SELECT i.indicator_code, i.name, i.topic, i.unit, d.title, d.definition, d.origin,
       min(v.year) AS first_year, max(v.year) AS last_year, count(DISTINCT v.country_code) AS countries
FROM indicators i JOIN observations v USING (indicator_code) LEFT JOIN described d USING (indicator_code)
GROUP BY ALL
"""

# The rank is among countries only: a group is not a competitor of its members.
FACT_SQL = """
SELECT o.indicator_code, o.country_code, o.year, o.value,
       o.value - b.value AS change_1y,
       CASE WHEN NOT c.is_group
            THEN rank() OVER (PARTITION BY o.indicator_code, o.year, c.is_group ORDER BY o.value DESC)
       END AS rank_in_world
FROM observations o JOIN dim_country c USING (country_code)
LEFT JOIN observations b
  ON b.indicator_code = o.indicator_code AND b.country_code = o.country_code AND b.year = o.year - 1
"""

PROFILE_SQL = f"""
SELECT country_code, year,
       {", ".join(f"max(value) FILTER (indicator_code = '{i.code}') AS {i.name}" for i in INDICATORS)}
FROM observations GROUP BY country_code, year
"""
