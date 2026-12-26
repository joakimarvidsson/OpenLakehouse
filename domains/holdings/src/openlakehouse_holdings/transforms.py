"""The SQL of the foreign holdings pipeline, for DuckDB. Kept apart from the steps, so that tests can run it alone."""

from __future__ import annotations

from .countries import ALL_COUNTRIES, ORGANISATIONS, REGION_TOTALS

# "n.a." is a value that the Treasury does not publish, often to protect a single investor. That is no mistake.
SILVER_SQL = """
SELECT b.dataset, b.country_code AS tic_code, last_day(try_strptime(b.date, '%Y-%m')) AS month_end, b.measure,
       try_cast(b.value AS DOUBLE) * 1e6 AS value_usd, b.country, b.date, b.value AS raw_value,
       b._batch_id, b._ingested_at,
       CASE
           WHEN k.tic_code IS NULL THEN 'unknown country'
           WHEN month_end IS NULL THEN 'unreadable month'
           WHEN try_cast(b.value AS DOUBLE) IS NULL OR NOT isfinite(try_cast(b.value AS DOUBLE)) THEN 'not a number'
           WHEN b.measure LIKE '%_pos' AND try_cast(b.value AS DOUBLE) < 0 THEN 'impossible holding'
       END AS reason
FROM batch b LEFT JOIN known k ON k.tic_code = b.country_code
WHERE b.value NOT IN ('n.a.', '') AND (k.tic_code IS NOT NULL OR NOT starts_with(b.country, 'Of Which: '))
"""

DIM_COUNTRY_SQL = """
SELECT k.country_code, coalesce(any_value(k.name), any_value(o.country)) AS country_name,
       k.is_group, k.region, k.tic_code,
       min(o.month_end) AS first_month, max(o.month_end) AS last_month
FROM observations o JOIN known k USING (tic_code) WHERE k.country_code IS NOT NULL
GROUP BY k.country_code, k.is_group, k.region, k.tic_code
"""

_VALUES = """
    SELECT tic_code, month_end,
           max(value_usd) FILTER (measure = 'for_treas_pos') AS treasuries_usd,
           max(value_usd) FILTER (measure = 'for_lt_treas_pos' AND dataset = 'us_treasuries') AS treasuries_long_usd,
           max(value_usd) FILTER (measure = 'for_st_treas_pos') AS treasuries_short_usd,
           max(value_usd) FILTER (measure = 'for_treas_net') AS treasuries_bought_usd,
           max(value_usd) FILTER (measure = 'for_lt_eqty_pos') AS stocks_usd,
           max(value_usd) FILTER (measure = 'for_lt_eqty_net') AS stocks_bought_usd,
           max(value_usd) FILTER (measure = 'for_lt_corp_pos') AS corporate_bonds_usd,
           max(value_usd) FILTER (measure = 'for_lt_agcy_pos') AS agency_bonds_usd,
           max(value_usd) FILTER (measure = 'us_lt_eqty_pos') AS stocks_held_by_us_usd,
           max(value_usd) FILTER (measure = 'us_lt_govt_bond_pos') AS government_bonds_held_by_us_usd,
           max(value_usd) FILTER (measure = 'us_lt_corp_bond_pos') AS corporate_bonds_held_by_us_usd
    FROM observations GROUP BY 1, 2
"""

MONTH_SQL = f"""
WITH v AS ({_VALUES}),
world AS (SELECT month_end, treasuries_usd FROM v WHERE tic_code = '99996')
SELECT k.country_code, v.* EXCLUDE (tic_code), v.treasuries_usd - y.treasuries_usd AS treasuries_change_1y_usd,
       round(100 * v.treasuries_usd / w.treasuries_usd, 2) AS treasuries_share_pct
FROM v JOIN known k USING (tic_code)
LEFT JOIN v y ON y.tic_code = v.tic_code AND y.month_end = last_day(v.month_end - INTERVAL 1 YEAR)
LEFT JOIN world w ON w.month_end = v.month_end
WHERE k.country_code IS NOT NULL
"""

SECTOR_SQL = f"""
WITH v AS ({_VALUES}),
world AS (SELECT month_end, treasuries_usd FROM v WHERE tic_code = '99996')
SELECT k.sector, v.month_end, v.treasuries_usd, v.treasuries_long_usd, v.treasuries_short_usd, v.treasuries_bought_usd,
       round(100 * v.treasuries_usd / w.treasuries_usd, 2) AS treasuries_share_pct,
       v.stocks_usd, v.stocks_bought_usd, v.corporate_bonds_usd, v.agency_bonds_usd
FROM v JOIN known k USING (tic_code) LEFT JOIN world w ON w.month_end = v.month_end
WHERE k.sector IS NOT NULL
"""

# Figures of the Treasury that have to agree: the regions add up to all countries, those with the organisations to the
# world, and long and short debt to all of it. A value is rounded to a million dollars.
_REGIONS = ", ".join(f"'{r}'" for r in REGION_TOTALS)
CHECKS_SQL = f"""
WITH total AS (
    SELECT measure, month_end, sum(value_usd) FILTER (tic_code IN ({_REGIONS})) AS regions,
           max(value_usd) FILTER (tic_code = '{ALL_COUNTRIES}') AS countries,
           coalesce(max(value_usd) FILTER (tic_code = '{ORGANISATIONS}'), 0) AS organisations,
           max(value_usd) FILTER (tic_code = '99996') AS world
    FROM observations WHERE measure IN ('for_treas_pos', 'us_lt_total_pos') GROUP BY 1, 2
),
parts AS (
    SELECT count(*) AS n, count_if(abs(treasuries_long_usd + treasuries_short_usd - treasuries_usd) > 1e7) AS off
    FROM ({_VALUES})
    WHERE treasuries_usd IS NOT NULL AND treasuries_long_usd IS NOT NULL AND treasuries_short_usd IS NOT NULL
)
SELECT count(*), count_if(NOT coalesce(abs(regions - countries) <= 1e7
                                       AND abs(countries + organisations - world) <= 1e7, false)),
       any_value(parts.n), any_value(parts.off)
FROM total, parts
"""
