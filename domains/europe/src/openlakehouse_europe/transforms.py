"""The SQL of the Europe pipeline, for DuckDB. Kept apart from the steps, so that tests can run it alone."""

from __future__ import annotations

from .indicators import INDICATORS

SILVER_SQL = """
SELECT b.indicator, p.country_code, try_strptime(b.month, '%Y-%m')::DATE AS month,
       try_cast(b.value AS DOUBLE) AS value, b.flag, b.eurostat_code, b.month AS raw_month, b.value AS raw_value,
       b._batch_id, b._ingested_at,
       CASE
           WHEN try_strptime(b.month, '%Y-%m') IS NULL THEN 'unreadable month'
           WHEN NOT coalesce(isfinite(try_cast(b.value AS DOUBLE)), false) THEN 'not a number'
           WHEN try_cast(b.value AS DOUBLE) NOT BETWEEN i.low AND i.high THEN 'impossible value'
       END AS reason
FROM batch b JOIN indicators i USING (indicator) JOIN places p USING (eurostat_code)
"""

DIM_COUNTRY_SQL = """
SELECT country_code, country_name, iso2, eurostat_code, status = 'Group' AS is_group, status, euro_since,
       euro_since IS NOT NULL AS uses_euro
FROM places WHERE country_code IN (SELECT country_code FROM observations)
"""

DIM_INDICATOR_SQL = """
SELECT i.indicator, i.title, i.topic, i.unit, i.eurostat_table, min(o.month) AS first_month,
       max(o.month) AS last_month, count(DISTINCT o.country_code) AS countries
FROM indicators i JOIN observations o USING (indicator) GROUP BY ALL
"""

# The rank is among the members of the European Union, today's members in every year.
FACT_SQL = """
SELECT o.indicator, o.country_code, o.month, o.value, round(o.value - m.value, 4) AS change_1m,
       round(o.value - y.value, 4) AS change_1y,
       CASE WHEN p.status = 'EU member'
            THEN rank() OVER (PARTITION BY o.indicator, o.month, p.status ORDER BY o.value DESC) END AS rank_in_eu,
       coalesce(regexp_matches(o.flag, '[peiu]'), false) AS is_provisional
FROM observations o JOIN places p USING (country_code)
LEFT JOIN observations m
  ON m.indicator = o.indicator AND m.country_code = o.country_code AND m.month = o.month - INTERVAL 1 MONTH
LEFT JOIN observations y
  ON y.indicator = o.indicator AND y.country_code = o.country_code AND y.month = o.month - INTERVAL 1 YEAR
"""

WIDE_SQL = f"""
WITH wide AS (
    SELECT country_code, month,
           {", ".join(f"max(value) FILTER (indicator = '{i.name}') AS {i.name}" for i in INDICATORS)}
    FROM observations GROUP BY country_code, month
)
SELECT w.*, round(w.bond_yield_pct - w.inflation_pct, 3) AS real_bond_yield_pct,
       round(100 * (w.industrial_production_index / nullif(y.industrial_production_index, 0) - 1), 2)
           AS industrial_growth_1y_pct
FROM wide w LEFT JOIN wide y ON y.country_code = w.country_code AND y.month = w.month - INTERVAL 1 YEAR
"""

# Eurostat's inflation is what its own index changed by in a year, so the two have to agree.
INFLATION_SQL = """
SELECT count(*), count_if(abs(100 * (w.price_index / nullif(y.price_index, 0) - 1) - w.inflation_pct) > 0.1)
FROM wide w JOIN wide y ON y.country_code = w.country_code AND y.month = w.month - INTERVAL 1 YEAR
WHERE w.price_index IS NOT NULL AND y.price_index IS NOT NULL AND w.inflation_pct IS NOT NULL
"""
