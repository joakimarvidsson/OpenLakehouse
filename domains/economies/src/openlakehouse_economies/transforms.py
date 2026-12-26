"""The SQL of the economies, for DuckDB. Kept apart from the steps, so that tests can run it alone. ``v`` has one number
for each economy, series and period."""

from __future__ import annotations

from .names import EURO_AREA, GROUPS, INFLATION, MONTH, OUTLOOK, QUARTER, REGIONS

_EURO = ", ".join(f"'{c}'" for c in EURO_AREA)
_KEPT = ", ".join(f"'{c}'" for c in [*REGIONS, *GROUPS])
_QUARTER_START = "make_date(left(period, 4)::INT, 3 * right(period, 1)::INT, 1)"

# Prices are in two tables: the newer one wins where it has a number.
SILVER_SQL = f"""
WITH o AS (
  SELECT CASE WHEN dataset LIKE 'prices%' THEN 'month' ELSE dataset END AS dataset, dataset = 'prices_before' AS older,
    economy, series, value,
    CASE WHEN economy IN ({_EURO}) THEN 'EURO' WHEN economy = 'EU27_2020' THEN 'EU' ELSE economy END AS economy_code,
    CASE WHEN dataset = 'month' OR dataset LIKE 'prices%' THEN strptime(period || '-01', '%Y-%m-%d')::DATE
      WHEN dataset = 'quarter' THEN {_QUARTER_START} ELSE make_date(period::INT, 12, 1) END AS month
  FROM raw
)
SELECT dataset, economy_code, series, last_day(month) AS period_end, try_cast(value AS DOUBLE) AS value
FROM o WHERE economy_code IN ({_KEPT}) AND isfinite(try_cast(value AS DOUBLE))
QUALIFY row_number() OVER (
  PARTITION BY dataset, economy_code, series, month ORDER BY older, list_position([{_EURO}], economy)) = 1
ORDER BY ALL
"""


def _columns(columns: list[tuple[str, str, float, str, str]]) -> str:
    return ",\n  ".join(
        f"max(value) FILTER (series = '{series}') * {factor!r} AS {name}" for name, series, factor, *_ in columns
    )


MONTH_SQL = f"""
SELECT * EXCLUDE (imports_usd), imports_usd, exports_usd - imports_usd AS trade_balance_usd FROM (
SELECT economy_code, period_end AS month_end,
  {_columns(MONTH)}
FROM v WHERE dataset = 'month' GROUP BY ALL)
ORDER BY month_end, economy_code
"""

QUARTER_SQL = f"""
SELECT economy_code, period_end AS quarter_end,
  {_columns(QUARTER)}
FROM v WHERE dataset = 'quarter' GROUP BY ALL ORDER BY quarter_end, economy_code
"""

# A year is a forecast until the OECD has seen the whole of it: from May on, last year is known.
OUTLOOK_SQL = f"""
SELECT economy_code, year(period_end)::INT AS year,
  coalesce({", ".join(f"max(value) FILTER (series = '{s}')" for s in INFLATION)}) AS inflation_pct,
  {", ".join(f"max(value) FILTER (series = '{s}') AS {n}" for n, s in OUTLOOK)},
  year(period_end) >= year($today::DATE - INTERVAL 4 MONTH) AS is_forecast
FROM v WHERE dataset = 'outlook' GROUP BY economy_code, period_end ORDER BY year, economy_code
"""

# The newest number of each indicator: countries publish at different speeds, so no month has them all.
NEWEST_SQL = """
SELECT v.economy_code, i.indicator, arg_max(v.value, v.period_end) * any_value(i.factor) AS value,
  any_value(i.unit) AS unit, max(v.period_end) AS period_end
FROM v JOIN indicators i ON i.dataset = v.dataset AND i.series = v.series
GROUP BY v.economy_code, i.indicator
HAVING max(v.period_end) > (SELECT max(period_end) FROM v WHERE dataset = 'month') - INTERVAL 1 YEAR
ORDER BY v.economy_code, i.indicator
"""
