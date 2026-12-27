"""The SQL of the credit pipeline, for DuckDB. Kept apart from the steps, so that tests can run it alone."""

from __future__ import annotations

# What each series is called here: the file, who borrows, from whom, valued how, and in which unit.
MEASURES: tuple[tuple[str, str, str, str, str, str], ...] = (
    *(
        (f"{name}_{unit}", "total_credit", who, lenders, value, code)
        for name, who, lenders, value in (
            ("households", "H", "A", "M"),
            ("companies", "N", "A", "M"),
            ("private", "P", "A", "M"),
            ("banks", "P", "B", "M"),
            ("government", "G", "A", "N"),
            ("government_market", "G", "A", "M"),
            ("total", "C", "A", "M"),
        )
        for unit, code in (("pct_gdp", "770"), ("usd_bn", "USD"))
    ),
    ("private_service_pct", "debt_service", "P", "", "", "367"),
    ("households_service_pct", "debt_service", "H", "", "", "367"),
    ("companies_service_pct", "debt_service", "N", "", "", "367"),
    ("gap_actual_pct", "credit_gap", "P", "A", "A", "770"),
    ("gap_trend_pct", "credit_gap", "P", "A", "B", "770"),
    ("gap_pp", "credit_gap", "P", "A", "C", "770"),
)

# A quarter without a value is delivered as NaN with the status M. That is no mistake, so it is left out.
SILVER_SQL = """
SELECT m.item, c.country_code,
       CASE WHEN regexp_full_match(b.period, '[12][0-9]{3}-Q[1-4]')
            THEN make_date(left(b.period, 4)::INT, 3 * right(b.period, 1)::INT - 2, 1) END AS quarter_start,
       try_cast(b.value AS DOUBLE) AS value,
       b.dataset, b.area, b.period, b.value AS raw_value, b._batch_id, b._ingested_at,
       CASE
           WHEN m.item IS NULL THEN 'unknown kind'
           WHEN c.country_code IS NULL THEN 'unknown country'
           WHEN quarter_start IS NULL THEN 'unreadable quarter'
           WHEN NOT coalesce(isfinite(try_cast(b.value AS DOUBLE)), false) THEN 'not a number'
           WHEN m.item <> 'gap_pp' AND try_cast(b.value AS DOUBLE) < 0 THEN 'debt below zero'
       END AS reason
FROM batch b
LEFT JOIN measures m ON m.dataset = b.dataset AND m.borrower = split_part(b.borrower, ':', 1)
    AND m.lender = split_part(coalesce(b.lender, ''), ':', 1) AND m.kind = split_part(coalesce(b.kind, ''), ':', 1)
    AND m.unit = split_part(b.unit, ':', 1)
LEFT JOIN countries c ON c.iso2 = split_part(b.area, ':', 1)
WHERE NOT (coalesce(b.status, '') LIKE 'M:%' AND coalesce(b.value, 'NaN') = 'NaN')
"""

AREAS_SQL = """
SELECT s.country_code, coalesce(any_value(c.name), trim(split_part(any_value(s.area), ':', 2))) AS country_name,
       split_part(any_value(s.area), ':', 1) AS iso2, bool_or(c.is_group) AS is_group,
       any_value(s._batch_id) AS _batch_id, max(s._ingested_at) AS _ingested_at
FROM sorted s JOIN countries c USING (country_code) WHERE s.reason IS NULL GROUP BY s.country_code
"""

DIM_COUNTRY_SQL = """
SELECT a.country_code, a.country_name, a.iso2, a.is_group,
       min(o.quarter_start) AS first_quarter, max(o.quarter_start) AS last_quarter,
       bool_or(o.item = 'private_service_pct') AS has_debt_service
FROM areas a JOIN observations o USING (country_code) GROUP BY ALL
"""

_COLUMNS = ",\n           ".join(f"max(value) FILTER (item = '{m[0]}') AS {m[0]}" for m in MEASURES)
_CHANGES = ",\n       ".join(
    f"round(q.{who}_pct_gdp - {ago}.{who}_pct_gdp, 1) AS {who}_change_{years}_pp"
    for who, ago, years in (
        ("households", "y1", "1y"),
        ("companies", "y1", "1y"),
        ("private", "y1", "1y"),
        ("private", "y5", "5y"),
        ("government", "y1", "1y"),
        ("government", "y5", "5y"),
    )
)
QUARTER_SQL = f"""
WITH q AS (
    SELECT country_code, quarter_start,
           {_COLUMNS}
    FROM observations GROUP BY ALL
)
SELECT q.country_code, q.quarter_start, last_day(q.quarter_start + INTERVAL 2 MONTH) AS quarter_end,
       q.* EXCLUDE (country_code, quarter_start, gap_actual_pct),
       -- Empty where banks would have lent more than there is: the breaks of the two series are smoothed apart.
       CASE WHEN q.banks_pct_gdp <= 1.005 * q.private_pct_gdp
            THEN round(least(100, 100 * q.banks_pct_gdp / nullif(q.private_pct_gdp, 0)), 1) END AS banks_share_pct,
       {_CHANGES}
FROM q
LEFT JOIN q y1 ON y1.country_code = q.country_code AND y1.quarter_start = q.quarter_start - INTERVAL 1 YEAR
LEFT JOIN q y5 ON y5.country_code = q.country_code AND y5.quarter_start = q.quarter_start - INTERVAL 5 YEAR
"""  # noqa: S608

# How often the parts are not the whole, in the newest four years of countries. The BIS takes the government at market
# value where it has that, else at face value, and rounds to 0.1. Further back it smooths the breaks of each sector for
# itself, and the groups mix both values, so there the parts may differ by some points without a mistake.
CHECKS_SQL = """
WITH newest AS (
    SELECT q.*, coalesce(government_market_pct_gdp, government_pct_gdp) AS state_pct_gdp
    FROM quarters q JOIN areas a USING (country_code)
    WHERE NOT a.is_group
        AND q.quarter_start > (SELECT max(quarter_start) FROM quarters) - INTERVAL 4 YEAR
)
SELECT count(households_pct_gdp + companies_pct_gdp + private_pct_gdp) AS sectors,
       count(*) FILTER (abs(households_pct_gdp + companies_pct_gdp - private_pct_gdp) > 0.25) AS sectors_off,
       count(private_pct_gdp + total_pct_gdp + state_pct_gdp) AS totals,
       count(*) FILTER (abs(private_pct_gdp + state_pct_gdp - total_pct_gdp) > 0.25) AS totals_off
FROM newest
"""
# The gaps come in a file of their own, with the credit that they are measured from.
GAP_CHECK_SQL = """
SELECT count(*) AS n, count(*) FILTER (abs(a.value - p.value) > 0.1) AS off
FROM observations a JOIN observations p USING (country_code, quarter_start)
WHERE a.item = 'gap_actual_pct' AND p.item = 'private_pct_gdp'
"""
