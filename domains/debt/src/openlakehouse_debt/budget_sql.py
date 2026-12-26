"""The SQL of the budget pipeline, for DuckDB. Kept apart from the steps, so that tests can run it alone."""

from __future__ import annotations

# Our key of a line: its group, and what it is in plain words. A line that is not here gets into the dimension, too.
LINES = {
    "individual_income_taxes": ("Income taxes", "Taxes on wages and other income of people"),
    "corporation_income_taxes": ("Income taxes", "Taxes on the profits of companies"),
    "employment_and_general_retirement": ("Payroll taxes", "What workers and employers pay for pensions and Medicare"),
    "unemployment_insurance": ("Payroll taxes", "What employers pay for unemployment insurance"),
    "other_retirement": ("Payroll taxes", "What government employees pay for their pensions"),
    "excise_taxes": ("Other income", "Taxes on goods such as fuel, tobacco and flights"),
    "estate_and_gift_taxes": ("Other income", "Taxes on inheritances and gifts"),
    "customs_duties": ("Customs duties", "Tariffs on imports, without what was paid back"),
    "miscellaneous_receipts": ("Other income", "Mostly profits of the Federal Reserve, fees and fines"),
    "national_defense": ("Defense and veterans", "Armed forces and nuclear weapons"),
    "veterans_benefits_and_services": ("Defense and veterans", "Pensions and health care of veterans"),
    "international_affairs": ("Other spending", "Diplomacy and foreign aid"),
    "general_science_space_and_technology": ("Other spending", "Research and the space agency NASA"),
    "energy": ("Other spending", "Energy supply and saving"),
    "natural_resources_and_environment": ("Other spending", "Water, parks, forests and the environment"),
    "agriculture": ("Other spending", "Support of farmers"),
    "commerce_and_housing_credit": ("Other spending", "Housing loans, banks' deposit insurance and the post"),
    "transportation": ("Other spending", "Roads, railways, flights and shipping"),
    "community_and_regional_development": ("Other spending", "Help for regions, and after disasters"),
    "education_training_employment_and_social_services": ("Other spending", "Schools, student loans and training"),
    "health": ("Health", "Medicaid for people with low incomes, and health research"),
    "medicare": ("Health", "Health insurance for people from 65 on, without the premiums that they pay"),
    "income_security": ("Pensions and support", "Food and housing aid, unemployment pay, pensions of civil servants"),
    "social_security": ("Pensions and support", "Public pensions, also for widows and disabled people"),
    "administration_of_justice": ("Other spending", "Police, courts, prisons and the border"),
    "general_government": ("Other spending", "Congress, tax collection and other administration"),
    "net_interest": ("Interest", "Interest on the national debt, without the interest that the government earns"),
    "undistributed_offsetting_receipts": (
        "Other spending",
        "Money that the government pays itself for pensions, and rents and royalties. It lowers the spending",
    ),
}

# The table has receipts first and then outlays, each with a line of the total. Lines without amounts are headings.
LINE_SQL = """
WITH read AS (
    SELECT record ->> 'record_date' AS raw_date, record ->> 'line_code_nbr' AS code,
           record ->> 'record_type_cd' AS type,
           trim(record ->> 'classification_desc', ' :') AS line, record ->> 'data_type_cd' = 'T' AS is_total,
           record ->> 'current_month_rcpt_outly_amt' AS raw_month, record ->> 'current_fytd_rcpt_outly_amt' AS raw_year,
           record::VARCHAR AS raw, _batch_id, _ingested_at
    FROM batch WHERE dataset = 'budget' AND record ->> 'data_type_cd' <> 'S'
    QUALIFY row_number() OVER (PARTITION BY raw_date, code ORDER BY _ingested_at DESC) = 1
), sided AS (
    SELECT *, max(try_cast(code AS INTEGER)) FILTER (type = 'F') OVER (PARTITION BY raw_date) AS last_outlay FROM read
)
SELECT CASE WHEN is_total THEN 'total' ELSE trim(regexp_replace(lower(line), '[^a-z0-9]+', '_', 'g'), '_') END
           AS line_key,
       CASE WHEN type = 'RSG' THEN 'Receipts' WHEN type = 'F' THEN 'Spending'
            WHEN is_total AND try_cast(code AS INTEGER) > last_outlay THEN 'Spending'
            WHEN is_total THEN 'Receipts' END AS side,
       line, is_total, try_cast(raw_date AS DATE) AS month_end, try_cast(raw_month AS DOUBLE) AS month_usd,
       try_cast(raw_year AS DOUBLE) AS year_to_date_usd, raw, _batch_id, _ingested_at,
       CASE WHEN month_end IS NULL OR month_end <> last_day(month_end) THEN 'unreadable date'
            WHEN side IS NULL OR line_key = '' THEN 'unknown line'
            WHEN month_usd IS NULL OR year_to_date_usd IS NULL OR NOT isfinite(month_usd + year_to_date_usd)
            THEN 'not a number' END AS reason
FROM sided
"""

# The main account had three names. Since April 2022 the balance at the end of the day is in the column of the opening.
# The other accounts were small, except in 2008 to 2011, and are gone.
CASH_SQL = """
WITH read AS (
    SELECT record ->> 'record_date' AS raw_date, record ->> 'account_type' AS account,
           CASE WHEN account LIKE '%Closing Balance' THEN record ->> 'open_today_bal'
                ELSE record ->> 'close_today_bal' END AS raw_cash,
           record::VARCHAR AS raw, _batch_id, _ingested_at
    FROM batch WHERE dataset = 'cash' AND record ->> 'account_type' IN ('Federal Reserve Account',
        'Treasury General Account (TGA)', 'Treasury General Account (TGA) Closing Balance')
    QUALIFY row_number() OVER (PARTITION BY raw_date ORDER BY _ingested_at DESC) = 1
)
SELECT try_cast(raw_date AS DATE) AS record_date, 1e6 * try_cast(raw_cash AS DOUBLE) AS cash_usd, raw, _batch_id,
       _ingested_at,
       CASE WHEN record_date IS NULL THEN 'unreadable date'
            WHEN cash_usd IS NULL OR NOT isfinite(cash_usd) THEN 'not a number'
            WHEN cash_usd NOT BETWEEN 0 AND 1e13 THEN 'impossible amount' END AS reason
FROM read
"""

# Months in which the lines are not the total that the Treasury prints, to 1000 dollars.
SUM_SQL = """
SELECT month_end, side, sum(month_usd) FILTER (NOT is_total) AS parts, max(month_usd) FILTER (is_total) AS total
FROM lines GROUP BY ALL
HAVING total IS NULL OR parts IS NULL OR abs(parts - total) > 1000
    OR abs(sum(year_to_date_usd) FILTER (NOT is_total) - max(year_to_date_usd) FILTER (is_total)) > 1000
ORDER BY 1, 2
"""

DIM_SQL = """
SELECT l.line_key, arg_max(l.line, l.month_end) AS line, arg_max(l.side, l.month_end) AS side,
       coalesce(max(k.line_group), CASE WHEN arg_max(l.side, l.month_end) = 'Receipts' THEN 'Other income'
                                        ELSE 'Other spending' END) AS line_group,
       max(k.meaning) AS meaning, min(l.month_end) AS first_month, max(l.month_end) AS last_month
FROM lines l LEFT JOIN known k USING (line_key) WHERE NOT l.is_total GROUP BY l.line_key
"""

# The sum since October has later corrections of the months before in it, and the single months do not. So twelve months
# are this sum, with the whole financial year before and without its part up to the same month.
_ROLLED = """
WITH dated AS (
    SELECT *, year(month_end + INTERVAL 3 MONTH)::INTEGER AS fiscal_year,
           last_day(month_end - INTERVAL 1 YEAR) AS year_before,
           make_date(CASE WHEN month(month_end) >= 10 THEN year(month_end) ELSE year(month_end) - 1 END, 9, 30)
               AS last_september
    FROM lines
), rolled AS (
    SELECT d.*, CASE WHEN month(d.month_end) = 9 THEN d.year_to_date_usd
                     ELSE d.year_to_date_usd + s.year_to_date_usd - b.year_to_date_usd END AS last_12m_usd
    FROM dated d
    LEFT JOIN lines s ON s.line_key = d.line_key AND s.side = d.side AND s.month_end = d.last_september
    LEFT JOIN lines b ON b.line_key = d.line_key AND b.side = d.side AND b.month_end = d.year_before
)
"""

MONTH_FACT_SQL = f"""{_ROLLED}
SELECT r.line_key, r.month_end, r.fiscal_year, r.month_usd AS amount_usd,
       r.year_to_date_usd AS fiscal_year_to_date_usd, round(r.last_12m_usd, 2) AS last_12m_usd,
       round(r.last_12m_usd - y.last_12m_usd, 2) AS change_1y_usd,
       CASE WHEN y.last_12m_usd > 0 THEN round(100 * (r.last_12m_usd / y.last_12m_usd - 1), 2) END AS change_1y_pct,
       round(100 * r.last_12m_usd / t.last_12m_usd, 2) AS share_12m_pct
FROM rolled r LEFT JOIN rolled y ON y.line_key = r.line_key AND y.side = r.side AND y.month_end = r.year_before
     LEFT JOIN rolled t ON t.is_total AND t.side = r.side AND t.month_end = r.month_end
WHERE NOT r.is_total
"""

TOTAL_FACT_SQL = f"""{_ROLLED}
SELECT r.month_end, r.fiscal_year, r.month_usd AS receipts_usd, s.month_usd AS spending_usd,
       round(r.month_usd - s.month_usd, 2) AS balance_usd,
       round(r.year_to_date_usd - s.year_to_date_usd, 2) AS fiscal_year_to_date_balance_usd,
       round(r.last_12m_usd, 2) AS receipts_12m_usd, round(s.last_12m_usd, 2) AS spending_12m_usd,
       round(r.last_12m_usd - s.last_12m_usd, 2) AS balance_12m_usd,
       round(100 * i.last_12m_usd / r.last_12m_usd, 2) AS interest_share_of_receipts_pct
FROM rolled r JOIN rolled s ON s.is_total AND s.side = 'Spending' AND s.month_end = r.month_end
     LEFT JOIN rolled i ON i.line_key = 'net_interest' AND i.month_end = r.month_end
WHERE r.is_total AND r.side = 'Receipts'
"""

# A year before is the last working day that is a year old, or up to a week older.
CASH_FACT_SQL = """
WITH ordered AS (SELECT *, lag(cash_usd) OVER (ORDER BY record_date) AS before FROM cash)
SELECT o.record_date, o.cash_usd, o.cash_usd - o.before AS change_1d_usd,
       CASE WHEN (o.record_date - INTERVAL 1 YEAR)::DATE - y.record_date <= 7
            THEN o.cash_usd - y.cash_usd END AS change_1y_usd
FROM ordered o ASOF LEFT JOIN cash y ON (o.record_date - INTERVAL 1 YEAR)::DATE >= y.record_date
"""

# Months that are missing between two others.
GAP_SQL = """
SELECT before, month_end FROM (
    SELECT month_end, lag(month_end) OVER (ORDER BY month_end) AS before FROM (SELECT DISTINCT month_end FROM lines)
) WHERE last_day(before + INTERVAL 1 DAY) <> month_end ORDER BY 1
"""
