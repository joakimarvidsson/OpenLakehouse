"""SQL of the mortgages pipeline. ``parts`` holds the values of the service and their names here."""

from __future__ import annotations

COUNT_SQL = """
SELECT year, coalesce(state, 'US') AS place, coalesce(lei, '') AS lei, p.split, p.part AS part, p.position,
       action::INTEGER AS action, sum(loans)::BIGINT AS loans, sum(amount) AS amount_usd
FROM counts_raw r JOIN parts p ON p.source_split = r.split AND p.source_part = r.part
GROUP BY ALL
"""

# The same applications, counted in six ways
DIFFER_SQL = """
SELECT count(*) FROM (
    SELECT year, place FROM (SELECT year, place, split, sum(loans) AS n FROM counts WHERE lei = '' GROUP BY ALL)
    GROUP BY ALL HAVING min(n) <> max(n) OR count(*) <> (SELECT count(DISTINCT source_split) FROM parts)
)
"""

_MEASURES = """
    coalesce(sum(loans) FILTER (action <> 6), 0)::BIGINT AS applications,
    coalesce(sum(loans) FILTER (action <= 3), 0)::BIGINT AS decided,
    coalesce(sum(loans) FILTER (action = 1), 0)::BIGINT AS loans,
    coalesce(sum(loans) FILTER (action = 3), 0)::BIGINT AS denied,
    round(100.0 * sum(loans) FILTER (action = 3) / nullif(sum(loans) FILTER (action <= 3), 0), 2) AS denied_pct,
    sum(amount_usd) FILTER (action = 1) AS lent_usd,
    round(sum(amount_usd) FILTER (action = 1) / nullif(sum(loans) FILTER (action = 1), 0)) AS mean_loan_usd
"""
_PURPOSES = """
    coalesce(sum(loans) FILTER (action = 1 AND part = 'Buying a home'), 0)::BIGINT AS purchase_loans,
    round(sum(amount_usd) FILTER (action = 1 AND part = 'Buying a home')
        / nullif(sum(loans) FILTER (action = 1 AND part = 'Buying a home'), 0)) AS mean_purchase_loan_usd,
    round(100.0 * sum(loans) FILTER (action = 3 AND part = 'Buying a home')
        / nullif(sum(loans) FILTER (action <= 3 AND part = 'Buying a home'), 0), 2) AS purchase_denied_pct,
    coalesce(sum(loans) FILTER (action = 1 AND part LIKE 'Refinancing%'), 0)::BIGINT AS refinance_loans,
    coalesce(sum(loans) FILTER (action = 1 AND part = 'Home improvement'), 0)::BIGINT AS improvement_loans
"""
_PLACE = f"""
WITH m AS (
    SELECT place, year, {_MEASURES}, {_PURPOSES}
    FROM counts WHERE lei = '' AND split = 'Purpose' GROUP BY ALL
), c AS (
    SELECT m.*, round(100.0 * m.loans / nullif(b.loans, 0) - 100, 2) AS loans_change_1y_pct,
           round(100.0 * m.purchase_loans / nullif(b.purchase_loans, 0) - 100, 2) AS purchase_change_1y_pct,
           round(m.denied_pct - b.denied_pct, 2) AS denied_change_1y_points
    FROM m LEFT JOIN m b ON b.place = m.place AND b.year = m.year - 1
)
"""
_PLACE_COLUMNS = """applications, decided, loans, denied, denied_pct, lent_usd, mean_loan_usd, purchase_loans,
       mean_purchase_loan_usd, purchase_denied_pct, refinance_loans, improvement_loans, loans_change_1y_pct,
       purchase_change_1y_pct, denied_change_1y_points"""
YEAR_SQL = f"{_PLACE} SELECT year, {_PLACE_COLUMNS} FROM c WHERE place = 'US' ORDER BY year"
STATE_SQL = f"""{_PLACE}
SELECT state_code, year, state_name, {_PLACE_COLUMNS},
       rank() OVER (PARTITION BY year ORDER BY denied_pct DESC NULLS LAST)::INTEGER AS denied_rank,
       rank() OVER (PARTITION BY year ORDER BY mean_purchase_loan_usd DESC NULLS LAST)::INTEGER AS purchase_loan_rank
FROM c JOIN states ON state_code = place ORDER BY state_code, year
"""

_GROUP = f"""
WITH m AS (
    SELECT place, year, split, part, position, {_MEASURES} FROM counts WHERE lei = '' GROUP BY ALL
), g AS (
    SELECT m.*, round(100.0 * m.loans / nullif(sum(m.loans) OVER (PARTITION BY m.place, m.year, m.split), 0), 2)
               AS share_pct,
           round(m.denied_pct - b.denied_pct, 2) AS denied_change_1y_points
    FROM m LEFT JOIN m b ON b.place = m.place AND b.split = m.split AND b.part = m.part AND b.year = m.year - 1
)
"""
_GROUP_COLUMNS = """applications, decided, loans, denied, denied_pct, denied_change_1y_points, share_pct, lent_usd,
       mean_loan_usd"""
GROUP_SQL = f"""{_GROUP}
SELECT year, split AS divided_by, part AS group_name, {_GROUP_COLUMNS}
FROM g WHERE place = 'US' ORDER BY year, split, position
"""
STATE_GROUP_SQL = f"""{_GROUP}
SELECT state_code, year, split AS divided_by, part AS group_name, state_name, {_GROUP_COLUMNS}
FROM g JOIN states ON state_code = place ORDER BY state_code, year, split, position
"""

DIM_LENDER_SQL = """
SELECT lei, max_by(name, year) AS lender, min(year)::INTEGER AS first_year, max(year)::INTEGER AS last_year,
       max_by(records, year)::BIGINT AS last_records
FROM lenders_raw GROUP BY lei ORDER BY lei
"""
LENDER_SQL = f"""
WITH m AS (SELECT lei, year, {_MEASURES}, {_PURPOSES} FROM counts WHERE lei <> '' GROUP BY ALL),
r AS (SELECT lei, year, max(records) AS records FROM lenders_raw GROUP BY ALL),
us AS (SELECT year, sum(loans) AS n FROM counts WHERE lei = '' AND place = 'US' AND split = 'Purpose' AND action = 1
       GROUP BY year),
s AS (
    SELECT m.*, d.lender, r.records, round(100.0 * m.loans / us.n, 2) AS share_pct
    FROM m JOIN us USING (year) JOIN dim_lender d USING (lei) JOIN r USING (lei, year)
)
SELECT s.lei, s.year, s.lender, rank() OVER (PARTITION BY s.year ORDER BY s.loans DESC)::INTEGER AS lender_rank,
       s.records::BIGINT AS records, s.applications, s.decided, s.loans, s.denied, s.denied_pct, s.share_pct,
       round(100.0 * s.loans / nullif(b.loans, 0) - 100, 2) AS loans_change_1y_pct, s.lent_usd, s.mean_loan_usd,
       s.purchase_loans, s.mean_purchase_loan_usd, s.purchase_denied_pct, s.refinance_loans, s.improvement_loans
FROM s LEFT JOIN s b ON b.lei = s.lei AND b.year = s.year - 1 ORDER BY s.lei, s.year
"""
