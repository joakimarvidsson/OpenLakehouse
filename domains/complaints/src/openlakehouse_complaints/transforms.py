"""The SQL of the complaints, for DuckDB. Kept apart from the steps, so that tests can run it alone."""

from __future__ import annotations

_GROWTH = "100 * (c.complaints / nullif(y.complaints, 0) - 1)"


def fact(part: str, column: str, more: str = "", join: str = "") -> str:
    """Complaints of each quarter and product by one more column, against the same quarter a year before."""
    return f"""
WITH c AS (
  SELECT value AS {column}, product_key, quarter_end, sum(complaints) AS complaints
  FROM counts WHERE part = '{part}' GROUP BY ALL
)
SELECT c.{column}, c.product_key, c.quarter_end, c.complaints, {_GROWTH} AS change_1y_pct{more}
FROM c LEFT JOIN c y ON y.{column} = c.{column} AND y.product_key = c.product_key
  AND y.quarter_end = last_day(c.quarter_end - INTERVAL 1 YEAR){join}
ORDER BY c.quarter_end, c.{column}, c.product_key
"""


COMPANY_SQL = fact("company", "company")
ISSUE_SQL = fact("issue", "issue")
STATE_SQL = fact(
    "state",
    "state_code",
    ", 1e5 * c.complaints / s.population AS per_100k_people",
    " LEFT JOIN states s ON s.state_code = c.state_code",
)

PRODUCT_SQL = f"""
WITH c AS (
  SELECT product_key, quarter_end, sum(complaints) FILTER (part = 'timely') AS complaints,
    sum(complaints) FILTER (part = 'timely' AND value = 'Yes') AS timely,
    sum(complaints) FILTER (part = 'company_response' AND value = 'Closed with monetary relief') AS money,
    sum(complaints) FILTER (part = 'company_response' AND value IN
      ('Closed with non-monetary relief', 'Closed with relief')) AS relief,
    sum(complaints) FILTER (part = 'company_response' AND value = 'In progress') AS in_progress
  FROM counts GROUP BY product_key, quarter_end
)
SELECT c.product_key, c.quarter_end, c.complaints, {_GROWTH} AS change_1y_pct,
  100 * c.complaints / sum(c.complaints) OVER (PARTITION BY c.quarter_end) AS share_pct,
  100 * c.timely / c.complaints AS timely_pct,
  100 * coalesce(c.money, 0) / nullif(c.complaints - coalesce(c.in_progress, 0), 0) AS money_back_pct,
  100 * coalesce(c.relief, 0) / nullif(c.complaints - coalesce(c.in_progress, 0), 0) AS other_relief_pct,
  coalesce(c.in_progress, 0) AS in_progress
FROM c LEFT JOIN c y ON y.product_key = c.product_key AND y.quarter_end = last_day(c.quarter_end - INTERVAL 1 YEAR)
WHERE c.complaints > 0 ORDER BY c.quarter_end, c.product_key
"""

DIM_COMPANY_SQL = """
SELECT company, arg_max(product_key, n) AS main_product_key, sum(n)::BIGINT AS complaints,
  min(first_quarter) AS first_quarter, max(last_quarter) AS last_quarter
FROM (
  SELECT value AS company, product_key, sum(complaints) AS n, min(quarter_end) AS first_quarter,
    max(quarter_end) AS last_quarter
  FROM counts WHERE part = 'company' GROUP BY ALL
) GROUP BY company ORDER BY company
"""

# What does not add up: a part of a product against the total of that product, and the products against all complaints.
# A few complaints in a million name no problem or no answer.
SUMS_SQL = """
SELECT quarter_end, product, part, sum(complaints) AS found, any_value(total) AS total
FROM counts WHERE part <> 'state' GROUP BY ALL
HAVING found > any_value(total) OR found < any_value(total) - greatest(5, 0.001 * any_value(total))
UNION ALL
SELECT quarter_end, '', 'product', sum(total), any_value(everything)
FROM (SELECT DISTINCT quarter_end, product, total, everything FROM counts) GROUP BY quarter_end
HAVING sum(total) <> any_value(everything)
ORDER BY ALL
"""
