"""The SQL of the debt pipeline, for DuckDB. Kept apart from the steps, so that tests can run it alone."""

from __future__ import annotations

# The two tables of the Treasury name the same security differently, such as "Bills" and "Treasury Bills". Every
# other name gives a key as it is, so that a new kind of security needs no change here.
_NAME = """regexp_replace(regexp_replace(name, '^Treasury (Bills|Notes|Bonds|Inflation-Indexed|Floating)', '\\1'),
                          ' \\((FRN|TIPS)\\)$', '')"""
_KEY = "trim(regexp_replace(lower(name), '[^a-z0-9]+', '_', 'g'), '_')"

DAY_SQL = """
WITH parsed AS (
    SELECT record ->> 'record_date' AS raw_date, try_cast(record ->> 'record_date' AS DATE) AS record_date,
           try_cast(record ->> 'tot_pub_debt_out_amt' AS DOUBLE) AS total_usd,
           try_cast(record ->> 'debt_held_public_amt' AS DOUBLE) AS public_usd,
           try_cast(record ->> 'intragov_hold_amt' AS DOUBLE) AS government_usd,
           record::VARCHAR AS raw, _batch_id, _ingested_at
    FROM batch WHERE dataset = 'day'
    QUALIFY row_number() OVER (PARTITION BY raw_date ORDER BY _ingested_at DESC) = 1
)
SELECT *, CASE WHEN record_date IS NULL THEN 'unreadable date'
               WHEN total_usd IS NULL OR NOT isfinite(total_usd) THEN 'not a number'
               WHEN total_usd <= 0 THEN 'impossible amount'
               WHEN abs(public_usd + government_usd - total_usd) > 1 THEN 'the parts are not the total' END AS reason
FROM parsed
"""

# The total lines are not stored: build_gold adds the securities up and compares the sum with the debt of that day.
MONTH_SQL = f"""
WITH named AS (
    SELECT dataset, record ->> 'record_date' AS raw_date, record ->> 'security_type_desc' AS type,
           coalesce(record ->> 'security_class_desc', record ->> 'security_desc') AS name,
           record ->> 'total_mil_amt' AS raw_total, record ->> 'avg_interest_rate_amt' AS raw_rate, record,
           _batch_id, _ingested_at
    FROM batch WHERE dataset IN ('month', 'rate')
    QUALIFY row_number() OVER (PARTITION BY dataset, raw_date, type, name ORDER BY _ingested_at DESC) = 1
), short AS (
    SELECT * REPLACE ({_NAME} AS name) FROM named
    WHERE type NOT LIKE 'Total%' AND name NOT LIKE 'Total%' AND NOT (dataset = 'rate' AND raw_rate = 'null')
)
SELECT {_KEY} AS security_key, name AS security, replace(type, 'Non-m', 'Nonm') = 'Marketable' AS is_marketable,
       try_cast(raw_date AS DATE) AS month_end,
       1e6 * try_cast(raw_total AS DOUBLE) AS total_usd,
       1e6 * try_cast(record ->> 'debt_held_public_mil_amt' AS DOUBLE) AS public_usd,
       1e6 * try_cast(record ->> 'intragov_hold_mil_amt' AS DOUBLE) AS government_usd,
       try_cast(raw_rate AS DOUBLE) AS avg_rate_pct,
       dataset, raw_date, record::VARCHAR AS raw, _batch_id, _ingested_at,
       CASE WHEN try_cast(raw_date AS DATE) IS NULL THEN 'unreadable date'
            WHEN dataset = 'month' AND (total_usd IS NULL OR NOT isfinite(total_usd)) THEN 'not a number'
            WHEN dataset = 'month' AND total_usd < 0 THEN 'impossible amount'
            WHEN dataset = 'rate' AND (avg_rate_pct IS NULL OR NOT isfinite(avg_rate_pct)) THEN 'not a number'
            WHEN dataset = 'rate' AND avg_rate_pct NOT BETWEEN 0 AND 30 THEN 'impossible rate' END AS reason
FROM short
"""

# Each month has a line for each kind of interest, with the sum since October, when the financial year begins.
INTEREST_SQL = """
SELECT record ->> 'expense_catg_desc' AS category, record ->> 'expense_group_desc' AS expense_group,
       record ->> 'expense_type_desc' AS expense_type, try_cast(record ->> 'record_date' AS DATE) AS month_end,
       contains(category, 'PUBLIC') AS is_public, try_cast(record ->> 'month_expense_amt' AS DOUBLE) AS month_usd,
       try_cast(record ->> 'fytd_expense_amt' AS DOUBLE) AS year_to_date_usd, record::VARCHAR AS raw, _batch_id,
       _ingested_at,
       CASE WHEN month_end IS NULL THEN 'unreadable date'
            WHEN month_usd IS NULL OR year_to_date_usd IS NULL OR NOT isfinite(month_usd + year_to_date_usd)
            THEN 'not a number' END AS reason
FROM batch WHERE dataset = 'interest'
QUALIFY row_number() OVER (PARTITION BY category, expense_group, expense_type, record ->> 'record_date'
                           ORDER BY _ingested_at DESC) = 1
"""

# Both services of the Treasury have the newest auctions. The one with a result counts, and then the one that was loaded
# last. An auction without a result is still to come or was called off, as on September 11, 2001: that is no mistake.
AUCTION_SQL = """
WITH read AS (
    SELECT record ->> 'cusip' AS cusip, try_cast(record ->> 'auction_date' AS DATE) AS auction_date,
           CASE WHEN record ->> 'inflation_index_security' = 'Yes' THEN 'treasury_inflation_protected_securities'
                WHEN record ->> 'floating_rate' = 'Yes' THEN 'floating_rate_notes'
                WHEN record ->> 'security_type' IN ('Bill', 'Note', 'Bond')
                THEN lower(record ->> 'security_type') || 's' END AS security_key,
           CASE WHEN record ->> 'security_type' = 'Bill' THEN record ->> 'security_term'
                ELSE record ->> 'original_security_term' END AS term,
           record ->> 'reopening' = 'Yes' AS is_reopening,
           try_cast(record ->> 'issue_date' AS DATE) AS issue_date,
           try_cast(record ->> 'maturity_date' AS DATE) AS maturity_date,
           try_cast(record ->> 'offering_amt' AS DOUBLE) AS offered_usd,
           try_cast(record ->> 'total_tendered' AS DOUBLE) AS bids_usd,
           try_cast(record ->> 'total_accepted' AS DOUBLE) AS sold_usd,
           try_cast(record ->> 'comp_accepted' AS DOUBLE) AS competitive_usd,
           try_cast(record ->> 'bid_to_cover_ratio' AS DOUBLE) AS bid_to_cover,
           coalesce(try_cast(record ->> 'high_yield' AS DOUBLE),
                    try_cast(record ->> 'high_investment_rate' AS DOUBLE)) AS yield_pct,
           try_cast(record ->> 'high_discnt_margin' AS DOUBLE) AS margin_pct,
           try_cast(record ->> 'indirect_bidder_accepted' AS DOUBLE) AS indirect_usd,
           try_cast(record ->> 'direct_bidder_accepted' AS DOUBLE) AS direct_usd,
           try_cast(record ->> 'primary_dealer_accepted' AS DOUBLE) AS dealers_usd,
           try_cast(record ->> 'soma_accepted' AS DOUBLE) AS federal_reserve_usd,
           record ->> 'total_accepted' AS raw_sold, record::VARCHAR AS raw, _batch_id, _ingested_at
    FROM batch WHERE dataset = 'auction'
    QUALIFY row_number() OVER (PARTITION BY record ->> 'cusip', record ->> 'auction_date'
                               ORDER BY raw_sold <> 'null' DESC, _ingested_at DESC) = 1
)
SELECT *, CASE WHEN coalesce(cusip, 'null') = 'null' THEN 'no number'
               WHEN auction_date IS NULL OR maturity_date IS NULL THEN 'unreadable date'
               WHEN security_key IS NULL OR coalesce(term, 'null') = 'null' THEN 'unknown security'
               WHEN sold_usd IS NULL OR NOT isfinite(sold_usd) THEN 'not a number'
               WHEN sold_usd <= 0 OR sold_usd > bids_usd THEN 'impossible amount'
               WHEN yield_pct NOT BETWEEN -5 AND 30 THEN 'impossible rate'
               WHEN abs(indirect_usd + direct_usd + dealers_usd - competitive_usd) > 1e6
               THEN 'the parts are not the total' END AS reason
FROM read WHERE raw_sold <> 'null'
"""

# Next to the auction before of the same kind and length, and to the average of the six before it. About once a year the
# Treasury tests its emergency system with a real sale of 25 million dollars to its dealers, a thousandth of the usual.
AUCTION_FACT_SQL = """
SELECT cusip, auction_date, security_key, term, is_reopening, offered_usd < 1e8 AS is_test, issue_date, maturity_date,
       offered_usd, bids_usd, sold_usd, bid_to_cover,
       round(avg(bid_to_cover) OVER (w ROWS BETWEEN 6 PRECEDING AND 1 PRECEDING), 2) AS bid_to_cover_before,
       yield_pct, round(yield_pct - lag(yield_pct) OVER w, 3) AS yield_change_pct, margin_pct,
       round(100 * indirect_usd / nullif(competitive_usd, 0), 2) AS indirect_share_pct,
       round(100 * direct_usd / nullif(competitive_usd, 0), 2) AS direct_share_pct,
       round(100 * dealers_usd / nullif(competitive_usd, 0), 2) AS dealers_share_pct, federal_reserve_usd
FROM auctions WINDOW w AS (PARTITION BY security_key, term, offered_usd < 1e8 ORDER BY auction_date, cusip)
"""

# The Treasury sells debt every week. A longer time without an auction means that some are not loaded.
AUCTION_GAP_SQL = """
SELECT before, auction_date FROM (
    SELECT auction_date, lag(auction_date) OVER (ORDER BY auction_date) AS before FROM auctions
) WHERE auction_date - before > 21 ORDER BY 1
"""

DIM_SQL = """
SELECT security_key, arg_max(security, month_end) AS security, arg_max(is_marketable, month_end) AS is_marketable,
       CASE WHEN NOT arg_max(is_marketable, month_end) THEN 'Not traded'
            WHEN security_key LIKE '%inflation%' THEN 'Rises with consumer prices'
            WHEN security_key = 'bills' THEN 'Up to 1 year' WHEN security_key = 'notes' THEN '2 to 10 years'
            WHEN security_key = 'bonds' THEN '20 or 30 years'
            WHEN security_key LIKE 'floating%' THEN '2 years, with a rate that changes each week'
            ELSE 'Other' END AS kind,
       min(month_end) AS first_month, max(month_end) AS last_month, count(*) AS months
FROM amounts GROUP BY security_key
"""

# What a year of interest costs at the average rate of the month. The rates cover nearly all of the debt.
MONTH_FACT_SQL = """
SELECT a.security_key, a.month_end, a.total_usd, a.public_usd, a.government_usd,
       round(100 * a.total_usd / sum(a.total_usd) OVER (PARTITION BY a.month_end), 3) AS share_pct,
       r.avg_rate_pct, round(a.total_usd * r.avg_rate_pct / 100, 2) AS interest_a_year_usd,
       round(100 * (a.total_usd / nullif(y.total_usd, 0) - 1), 2) AS change_1y_pct
FROM amounts a LEFT JOIN rates r USING (security_key, month_end)
LEFT JOIN amounts y ON y.security_key = a.security_key AND y.month_end = last_day(a.month_end - INTERVAL 1 YEAR)
"""

# A year before is the last working day that is a year old, or up to a week older.
DAY_FACT_SQL = """
WITH ordered AS (SELECT *, lag(total_usd) OVER (ORDER BY record_date) AS before FROM days)
SELECT o.record_date, o.total_usd, o.public_usd, o.government_usd, round(o.total_usd - o.before, 2) AS change_1d_usd,
       CASE WHEN (o.record_date - INTERVAL 1 YEAR)::DATE - y.record_date <= 7
            THEN round(o.total_usd - y.total_usd, 2) END AS change_1y_usd,
       CASE WHEN (o.record_date - INTERVAL 1 YEAR)::DATE - y.record_date <= 7
            THEN round(100 * (o.total_usd / y.total_usd - 1), 2) END AS change_1y_pct
FROM ordered o ASOF LEFT JOIN days y ON (o.record_date - INTERVAL 1 YEAR)::DATE >= y.record_date
"""

# Months whose securities do not add up to the debt of the same day, to a thousandth. Not every month ends on a working
# day, so not every month can be compared.
SUM_SQL = """
SELECT m.month_end, m.total, d.total_usd FROM (
    SELECT month_end, sum(total_usd) AS total FROM amounts GROUP BY 1
) m JOIN days d ON d.record_date = m.month_end WHERE abs(m.total / d.total_usd - 1) > 0.001 ORDER BY 1
"""

INTEREST_FACT_SQL = """
WITH months AS (
    SELECT month_end, year(month_end + INTERVAL 3 MONTH)::INTEGER AS fiscal_year, sum(month_usd) AS interest_usd,
           coalesce(sum(month_usd) FILTER (is_public), 0) AS public_usd,
           coalesce(sum(month_usd) FILTER (NOT is_public), 0) AS government_usd,
           sum(year_to_date_usd) AS fiscal_year_to_date_usd
    FROM interest GROUP BY month_end
), rolled AS (
    SELECT *, sum(interest_usd) OVER w AS last_12, count(*) OVER w AS n
    FROM months WINDOW w AS (ORDER BY month_end RANGE BETWEEN INTERVAL 340 DAYS PRECEDING AND CURRENT ROW)
), years AS (SELECT * EXCLUDE (last_12, n), CASE WHEN n = 12 THEN last_12 END AS interest_12m_usd FROM rolled)
SELECT m.month_end, m.fiscal_year, round(m.interest_usd, 2) AS interest_usd, round(m.public_usd, 2) AS public_usd,
       round(m.government_usd, 2) AS government_usd, round(m.fiscal_year_to_date_usd, 2) AS fiscal_year_to_date_usd,
       round(m.interest_12m_usd, 2) AS interest_12m_usd,
       round(100 * (m.interest_12m_usd / nullif(y.interest_12m_usd, 0) - 1), 2) AS change_1y_pct
FROM years m LEFT JOIN years y ON y.month_end = last_day(m.month_end - INTERVAL 1 YEAR)
"""

# Months that are not what the sum since October grew by. The month before has to be there, or it is October.
INTEREST_SUM_SQL = """
SELECT m.month_end, m.interest_usd, m.fiscal_year_to_date_usd - coalesce(b.fiscal_year_to_date_usd, 0) AS grown
FROM interest_months m LEFT JOIN interest_months b ON b.month_end = last_day(m.month_end - INTERVAL 1 MONTH)
     AND b.fiscal_year = m.fiscal_year
WHERE (b.month_end IS NOT NULL OR month(m.month_end) = 10) AND abs(m.interest_usd - grown) > 1000 ORDER BY 1
"""
