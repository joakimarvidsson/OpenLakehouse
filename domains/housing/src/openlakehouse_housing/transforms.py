"""The SQL of the house prices pipeline, for DuckDB. Kept apart from the steps, so that tests can run it alone."""

from __future__ import annotations

# The FHFA publishes several indexes for one place. Two of them are its main ones and go back furthest. The others
# (with records of counties, without cities, of mobile homes, of Puerto Rico) stay in Bronze.
WANTED = "index_type = 'traditional' AND flavor IN ('all-transactions', 'purchase-only')"

SILVER_SQL = f"""
WITH named AS (
    SELECT *, CASE level WHEN 'State' THEN 'state' WHEN 'MSA' THEN 'metro'
                         WHEN 'USA or Census Division' THEN if(place_id = 'USA', 'country', 'division') END AS kind,
           CASE level WHEN 'State' THEN [place_id]
                      WHEN 'MSA' THEN regexp_extract_all(regexp_extract(place_name, ', ([A-Z-]+)', 1), '[A-Z]{{2}}')
           END AS states
    FROM batch WHERE {WANTED}
)
SELECT CASE WHEN b.flavor = 'purchase-only' THEN 'purchases' ELSE 'all' END AS measure,
       b.frequency, b.place_id AS place_code,
       CASE WHEN b.frequency = 'monthly' THEN last_day(try_strptime(b.year || '-' || b.period, '%Y-%m'))
            WHEN try_cast(b.period AS INTEGER) BETWEEN 1 AND 4
            THEN last_day(try_strptime(b.year || '-' || 3 * try_cast(b.period AS INTEGER), '%Y-%m'))
       END AS period_end,
       try_cast(b.index_nsa AS DOUBLE) AS index_value, try_cast(b.index_sa AS DOUBLE) AS index_adjusted,
       b.kind, b.states, trim(replace(b.place_name, '(MSAD)', '')) AS place_name,
       b.place_name LIKE '%(MSAD)%' AS is_part_of_city,
       b.level, b.year, b.period, b.index_nsa AS raw_value, b._batch_id, b._ingested_at,
       CASE
           WHEN b.kind IS NULL OR b.place_id IS NULL THEN 'unknown kind of place'
           WHEN b.kind IN ('state', 'metro') AND d.state_code IS NULL THEN 'unknown state'
           WHEN b.frequency NOT IN ('monthly', 'quarterly') THEN 'unknown frequency'
           WHEN period_end IS NULL THEN 'unreadable period'
           WHEN NOT coalesce(isfinite(try_cast(b.index_nsa AS DOUBLE)), false) THEN 'not a number'
           WHEN try_cast(b.index_nsa AS DOUBLE) <= 0 OR try_cast(b.index_sa AS DOUBLE) <= 0 THEN 'impossible index'
       END AS reason
FROM named b LEFT JOIN divisions d ON d.state_code = b.states[1]
"""

PLACES_SQL = """
SELECT s.place_code, any_value(s.place_name) AS place_name, any_value(s.kind) AS kind,
       any_value(s.states[1]) AS state_code, array_to_string(any_value(s.states), ', ') AS state_codes,
       coalesce(any_value(d.division_code), any_value(s.place_code) FILTER (s.kind = 'division')) AS division_code,
       bool_or(s.is_part_of_city) AS is_part_of_city,
       any_value(s._batch_id) AS _batch_id, max(s._ingested_at) AS _ingested_at
FROM sorted s LEFT JOIN divisions d ON d.state_code = s.states[1] WHERE s.reason IS NULL GROUP BY s.place_code
"""

DIM_PLACE_SQL = """
SELECT p.place_code, p.place_name, p.kind, p.state_code, p.state_codes, p.division_code, v.place_name AS division_name,
       p.is_part_of_city, o.first_quarter, o.last_quarter
FROM places p
LEFT JOIN places v ON v.place_code = p.division_code
LEFT JOIN (SELECT place_code, min(period_end) AS first_quarter, max(period_end) AS last_quarter
           FROM observations WHERE frequency = 'quarterly' GROUP BY 1) o ON o.place_code = p.place_code
"""

# The index of a state starts at 100 in 1980 and that of a city in another year, so levels cannot be compared. Here the
# average of 2000 is 100 for every place.
QUARTER_SQL = """
WITH a AS (
    SELECT o.place_code, o.period_end AS quarter_end, 100 * o.index_value / b.base AS price_index
    FROM observations o
    JOIN (SELECT place_code, avg(index_value) AS base FROM observations
          WHERE measure = 'all' AND frequency = 'quarterly' AND year(period_end) = 2000 GROUP BY 1) b USING (place_code)
    WHERE o.measure = 'all' AND o.frequency = 'quarterly'
),
p AS (
    SELECT place_code, period_end AS quarter_end, index_adjusted FROM observations
    WHERE measure = 'purchases' AND frequency = 'quarterly'
)
SELECT a.place_code, a.quarter_end, round(a.price_index, 2) AS price_index,
       round(100 * (a.price_index / y.price_index - 1), 2) AS change_1y_pct,
       round(100 * (a.price_index / f.price_index - 1), 2) AS change_5y_pct,
       round(100 * (a.price_index / max(a.price_index) OVER w - 1), 2) AS below_peak_pct,
       round(100 * (p.index_adjusted / q.index_adjusted - 1), 2) AS purchases_change_1y_pct
FROM a
LEFT JOIN a y ON y.place_code = a.place_code AND y.quarter_end = last_day(a.quarter_end - INTERVAL 1 YEAR)
LEFT JOIN a f ON f.place_code = a.place_code AND f.quarter_end = last_day(a.quarter_end - INTERVAL 5 YEAR)
LEFT JOIN p ON p.place_code = a.place_code AND p.quarter_end = a.quarter_end
LEFT JOIN p q ON q.place_code = a.place_code AND q.quarter_end = last_day(a.quarter_end - INTERVAL 1 YEAR)
WINDOW w AS (PARTITION BY a.place_code ORDER BY a.quarter_end ROWS UNBOUNDED PRECEDING)
"""

MONTH_SQL = """
WITH m AS (
    SELECT place_code, period_end AS month_end, index_adjusted FROM observations
    WHERE measure = 'purchases' AND frequency = 'monthly'
)
SELECT m.place_code, m.month_end, m.index_adjusted AS price_index_1991,
       round(100 * (m.index_adjusted / b.index_adjusted - 1), 2) AS change_1m_pct,
       round(100 * (m.index_adjusted / y.index_adjusted - 1), 2) AS change_1y_pct
FROM m
LEFT JOIN m b ON b.place_code = m.place_code AND b.month_end = last_day(m.month_end - INTERVAL 1 MONTH)
LEFT JOIN m y ON y.place_code = m.place_code AND y.month_end = last_day(m.month_end - INTERVAL 1 YEAR)
"""

# Figures of the FHFA that have to agree with each other: the country rose more than its slowest division and less than
# its fastest one, and its months tell the same as its quarters.
CHECKS_SQL = """
WITH spans AS (
    SELECT f.quarter_end, min(f.change_1y_pct) AS low, max(f.change_1y_pct) AS high
    FROM quarters f JOIN places d USING (place_code) WHERE d.kind = 'division' GROUP BY 1
),
inside AS (
    SELECT count(*) AS n, count_if(u.change_1y_pct NOT BETWEEN s.low - 0.1 AND s.high + 0.1) AS off
    FROM quarters u JOIN spans s USING (quarter_end) WHERE u.place_code = 'USA' AND u.change_1y_pct IS NOT NULL
),
means AS (
    SELECT last_day(date_trunc('quarter', month_end) + INTERVAL 2 MONTH) AS quarter_end,
           avg(price_index_1991) AS price
    FROM months WHERE place_code = 'USA' GROUP BY 1 HAVING count(*) = 3
),
same AS (
    SELECT count(*) AS n, count_if(abs(100 * (a.price / b.price - 1) - u.purchases_change_1y_pct) > 1) AS off
    FROM means a JOIN means b ON b.quarter_end = last_day(a.quarter_end - INTERVAL 1 YEAR)
    JOIN quarters u ON u.quarter_end = a.quarter_end AND u.place_code = 'USA'
)
SELECT inside.n, inside.off, same.n, same.off FROM inside, same
"""
