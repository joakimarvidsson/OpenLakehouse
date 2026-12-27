"""The SQL of the filings pipeline, for DuckDB. Kept apart from the steps, so that tests can run it alone."""

from __future__ import annotations

# One row for each figure in Bronze: the newest delivery, typed, with the reason when it cannot be used.
FIGURES_SQL = """
WITH newest AS (
    SELECT *, row_number() OVER (PARTITION BY cik, concept, frame ORDER BY _ingested_at DESC) AS rn FROM batch
), typed AS (
    SELECT *, try_cast(cik AS BIGINT) AS cik_n, try_cast(value AS DOUBLE) AS v, frame LIKE '%I' AS at_day,
           frame LIKE 'CY____Q_' AS of_quarter, try_cast(period_start AS DATE) AS d0, try_cast(period_end AS DATE) AS d1
    FROM newest WHERE rn = 1
)
SELECT lpad(CAST(cik_n AS VARCHAR), 10, '0') AS company_id, concept, unit, frame,
       CAST(substr(frame, 3, 4) AS INTEGER) AS calendar_year, d0 AS first_day, d1 AS last_day, v AS amount,
       trim(replace(entity_name, chr(160), ' ')) AS entity_name, loc, accession, _batch_id, _ingested_at,
       cik AS raw_cik, value AS raw_value,
       CASE WHEN cik_n IS NULL OR cik_n <= 0 THEN 'missing company'
            WHEN d1 IS NULL OR (NOT at_day AND d0 IS NULL) THEN 'unparseable period'
            WHEN v IS NULL OR NOT isfinite(v) THEN 'not a number'
            WHEN of_quarter AND d1 - d0 NOT BETWEEN 60 AND 125 THEN 'not a quarter'
            WHEN NOT at_day AND NOT of_quarter AND d1 - d0 NOT BETWEEN 340 AND 390 THEN 'not a whole year'
            WHEN unit = 'USD' AND abs(v) > 2e13 THEN 'more than any company has'
            WHEN unit <> 'USD' AND abs(v) > 1e6 THEN 'more than any share earns'
            WHEN concept = 'Assets' AND v < 0 THEN 'negative assets'
            WHEN v < 0 AND (concept LIKE 'Payments%' OR concept LIKE 'LongTermDebt%' OR concept LIKE 'CashAnd%')
            THEN 'below zero'
       END AS reason
FROM typed
"""

# The details of a company, out of the JSON that the SEC delivers.
COMPANIES_SQL = """
SELECT cik AS company_id, trim(company ->> '$.name') AS name, company ->> '$.tickers[0]' AS ticker,
       company ->> '$.exchanges[0]' AS exchange, nullif(company ->> '$.sic', '') AS sic,
       nullif(company ->> '$.sicDescription', '') AS industry,
       nullif(trim(company ->> '$.addresses.business.city'), '') AS city,
       nullif(company ->> '$.addresses.business.stateOrCountry', '') AS address_state,
       nullif(company ->> '$.addresses.business.zipCode', '') AS postal_code,
       nullif(company ->> '$.stateOfIncorporation', '') AS incorporated_in,
       nullif(company ->> '$.category', '') AS filer_category, _batch_id, _ingested_at
FROM (SELECT *, row_number() OVER (PARTITION BY cik ORDER BY _ingested_at DESC) AS rn FROM companies_raw)
WHERE rn = 1 AND nullif(trim(company ->> '$.name'), '') IS NOT NULL
"""

# Some filings do not say where the company is: there the SEC delivers a dash. Then the address counts.
DIM_SQL = """
WITH seen AS (
    SELECT company_id, arg_max(entity_name, (last_day, accession)) FILTER (entity_name <> '') AS entity_name,
           arg_max(loc, (last_day, accession)) FILTER (length(loc) > 1) AS loc,
           min(calendar_year) FILTER (frame NOT LIKE '%I') AS first_year,
           max(calendar_year) FILTER (frame NOT LIKE '%I') AS last_year
    FROM (SELECT * FROM figures
          UNION ALL BY NAME SELECT * REPLACE ('' AS frame, NULL AS calendar_year) FROM quarter_figures)
    GROUP BY company_id
)
SELECT s.company_id, coalesce(c.name, s.entity_name, s.company_id) AS name, c.ticker, c.exchange, c.sic, c.industry,
       upper(c.city) AS city, c.postal_code, l.state_code, l.state, l.region,
       CASE WHEN l.state_code IS NOT NULL THEN 'US' ELSE split_part(s.loc, '-', 1) END AS country_code,
       c.incorporated_in, c.filer_category, s.first_year, s.last_year, f.filings_since
FROM seen s LEFT JOIN companies c USING (company_id)
     LEFT JOIN (SELECT company_id, min(filed_on) AS filings_since FROM filings GROUP BY 1) f USING (company_id)
     LEFT JOIN states l ON coalesce(s.loc, 'US-' || c.address_state) = 'US-' || l.state_code
ORDER BY 1
"""

# Companies name their sales, investments and debts in different ways. The first that a company reports is used. Profit
# and equity are those of its own shareholders. Where only that is told, other owners of its subsidiaries count, too.
FACT_SQL = """
WITH yearly AS (
    SELECT company_id, calendar_year, max(first_day) AS first_day, max(last_day) AS last_day,
           coalesce(max(amount) FILTER (concept = 'Revenues'),
                    max(amount) FILTER (concept = 'RevenuesNetOfInterestExpense'),
                    max(amount) FILTER (concept = 'RevenueFromContractWithCustomerExcludingAssessedTax'),
                    max(amount) FILTER (concept = 'RevenueFromContractWithCustomerIncludingAssessedTax')) AS revenue,
           max(amount) FILTER (concept = 'OperatingIncomeLoss') AS operating_income,
           coalesce(max(amount) FILTER (concept = 'NetIncomeLoss'),
                    max(amount) FILTER (concept = 'ProfitLoss')) AS net_income,
           max(amount) FILTER (concept = 'NetCashProvidedByUsedInOperatingActivities') AS operating_cash_flow,
           max(amount) FILTER (concept = 'ResearchAndDevelopmentExpense') AS research_and_development,
           max(amount) FILTER (concept = 'EarningsPerShareDiluted') AS earnings_per_share,
           coalesce(max(amount) FILTER (concept = 'PaymentsToAcquirePropertyPlantAndEquipment'),
                    max(amount) FILTER (concept = 'PaymentsToAcquireProductiveAssets')) AS capital_expenditure,
           coalesce(max(amount) FILTER (concept = 'PaymentsOfDividendsCommonStock'),
                    max(amount) FILTER (concept = 'PaymentsOfOrdinaryDividends'),
                    max(amount) FILTER (concept = 'PaymentsOfDividends')) AS dividends_paid,
           max(amount) FILTER (concept = 'PaymentsForRepurchaseOfCommonStock') AS share_buybacks,
           max(amount) FILTER (concept = 'ShareBasedCompensation') AS stock_compensation,
           mode(accession ORDER BY accession) AS accession  -- the filing that most of the figures are from
    FROM figures WHERE frame NOT LIKE '%I' GROUP BY company_id, calendar_year
), year_end AS (
    SELECT company_id, last_day, max(amount) FILTER (concept = 'Assets') AS assets,
           coalesce(max(amount) FILTER (concept = 'StockholdersEquity'),
                    max(amount) FILTER (
                        concept = 'StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest'
                    )) AS equity,
           max(amount) FILTER (concept = 'CashAndCashEquivalentsAtCarryingValue') AS cash,
           coalesce(max(amount) FILTER (concept = 'LongTermDebt'),
                    max(amount) FILTER (concept = 'LongTermDebtNoncurrent')
                    + coalesce(max(amount) FILTER (concept = 'LongTermDebtCurrent'), 0),
                    max(amount) FILTER (concept = 'LongTermDebtAndCapitalLeaseObligations')) AS long_term_debt
    FROM figures WHERE frame LIKE '%I' GROUP BY company_id, last_day
)
SELECT y.company_id, y.calendar_year, y.first_day AS year_started_on, y.last_day AS year_ended_on, y.revenue,
       y.operating_income, y.net_income, y.operating_cash_flow, y.research_and_development, y.earnings_per_share,
       y.capital_expenditure, y.operating_cash_flow - y.capital_expenditure AS free_cash_flow, y.dividends_paid,
       y.share_buybacks, y.stock_compensation, e.assets, e.equity, e.cash, e.long_term_debt,
       CASE WHEN y.revenue > 0 THEN y.net_income / y.revenue END AS net_margin,
       CASE WHEN p.revenue > 0 THEN y.revenue / p.revenue - 1 END AS revenue_growth,
       'https://www.sec.gov/Archives/edgar/data/' || CAST(CAST(y.company_id AS BIGINT) AS VARCHAR) || '/'
           || replace(y.accession, '-', '') || '/' AS filing_url
FROM yearly y LEFT JOIN year_end e ON e.company_id = y.company_id AND e.last_day = y.last_day
     LEFT JOIN yearly p ON p.company_id = y.company_id AND p.calendar_year = y.calendar_year - 1
ORDER BY y.calendar_year, y.company_id
"""

# Few companies report their last quarter by itself: it is in the figures of the year. So it is the year without the
# three quarters before, where all three are there and fill the rest of the year. Profits for one share do not add up.
QUARTERS_SQL = """
WITH reported AS (
    SELECT company_id, concept, unit, first_day, last_day, amount, accession, false AS is_calculated,
           calendar_year * 4 + CAST(substr(frame, 8, 1) AS INTEGER) - 1 AS n
    FROM quarter_figures
), calculated AS (
    SELECT y.company_id, y.concept, y.unit, max(q.last_day) + 1 AS first_day, y.last_day,
           y.amount - sum(q.amount) AS amount, y.accession, true AS is_calculated, max(q.n) + 1 AS n
    FROM figures y JOIN reported q ON q.company_id = y.company_id AND q.concept = y.concept
         AND q.first_day >= y.first_day - 7 AND q.last_day < y.last_day - 60
    WHERE y.frame NOT LIKE '%I' AND y.unit = 'USD'
    GROUP BY y.company_id, y.concept, y.unit, y.frame, y.first_day, y.last_day, y.amount, y.accession
    HAVING count(*) = 3 AND max(q.n) - min(q.n) = 2 AND abs(min(q.first_day) - y.first_day) <= 7
       AND y.last_day - max(q.last_day) BETWEEN 61 AND 126
), every AS (
    SELECT * FROM reported
    UNION ALL
    SELECT c.* FROM calculated c ANTI JOIN reported r USING (company_id, concept, n)
    WHERE c.amount >= 0 OR c.concept IN ('NetIncomeLoss', 'ProfitLoss', 'OperatingIncomeLoss')
), quarterly AS (
    SELECT company_id, n, max(first_day) AS first_day, max(last_day) AS last_day,
           coalesce(max(amount) FILTER (concept = 'Revenues'),
                    max(amount) FILTER (concept = 'RevenuesNetOfInterestExpense'),
                    max(amount) FILTER (concept = 'RevenueFromContractWithCustomerExcludingAssessedTax'),
                    max(amount) FILTER (concept = 'RevenueFromContractWithCustomerIncludingAssessedTax')) AS revenue,
           max(amount) FILTER (concept = 'OperatingIncomeLoss') AS operating_income,
           coalesce(max(amount) FILTER (concept = 'NetIncomeLoss'),
                    max(amount) FILTER (concept = 'ProfitLoss')) AS net_income,
           max(amount) FILTER (concept = 'ResearchAndDevelopmentExpense') AS research_and_development,
           max(amount) FILTER (concept = 'EarningsPerShareDiluted') AS earnings_per_share,
           bool_or(is_calculated) AS is_calculated, mode(accession ORDER BY accession) AS accession
    FROM every GROUP BY company_id, n
)
SELECT q.company_id, CAST(q.n // 4 AS INTEGER) AS calendar_year, CAST(q.n % 4 + 1 AS INTEGER) AS calendar_quarter,
       q.first_day AS quarter_started_on, q.last_day AS quarter_ended_on, q.revenue, q.operating_income, q.net_income,
       q.research_and_development, q.earnings_per_share,
       CASE WHEN q.revenue > 0 THEN q.net_income / q.revenue END AS net_margin,
       CASE WHEN p.revenue > 0 THEN q.revenue / p.revenue - 1 END AS revenue_growth_1y, q.is_calculated,
       'https://www.sec.gov/Archives/edgar/data/' || CAST(CAST(q.company_id AS BIGINT) AS VARCHAR) || '/'
           || replace(q.accession, '-', '') || '/' AS filing_url
FROM quarterly q LEFT JOIN quarterly p ON p.company_id = q.company_id AND p.n = q.n - 4
ORDER BY q.n, q.company_id
"""

_FOLDER = "'https://www.sec.gov/Archives/edgar/data/' || CAST(CAST(cik AS BIGINT) AS VARCHAR) || '/'"

FILINGS_SQL = f"""
SELECT cik AS company_id, accession, form, try_cast(filing_date AS DATE) AS filed_on,
       try_cast(report_date AS DATE) AS reported_on, items, description,
       {_FOLDER} || replace(accession, '-', '') || '/' || coalesce(document, '') AS filing_url,
       filing_date, _batch_id, _ingested_at,
       CASE WHEN NOT coalesce(regexp_full_match(accession, '\\d{{10}}-\\d{{2}}-\\d{{6}}'), false)
            THEN 'unreadable number'
            WHEN form IS NULL THEN 'no form'
            WHEN filed_on IS NULL OR year(filed_on) < 1993 THEN 'unreadable date' END AS reason
FROM filings_raw QUALIFY row_number() OVER (PARTITION BY cik, accession ORDER BY _ingested_at DESC) = 1
"""

# The SEC knows hundreds of forms. These kinds are what people ask for. An "/A" at the end is a correction.
FILING_FACT_SQL = """
SELECT company_id, accession, form,
       CASE WHEN form IN ('10-K', '10-K/A', '10-KT', '20-F', '20-F/A', '40-F') THEN 'Annual report'
            WHEN form IN ('10-Q', '10-Q/A', '10-QT') THEN 'Quarterly report'
            WHEN form IN ('8-K', '8-K/A', '6-K', '6-K/A') THEN 'Event'
            WHEN form IN ('3', '3/A', '4', '4/A', '5', '5/A') THEN 'Holdings and trades of insiders'
            WHEN form IN ('144', '144/A') THEN 'Planned sale by an insider'
            WHEN form LIKE 'DEF%14%' OR form LIKE 'PRE%14%' THEN 'Shareholder meeting'
            WHEN form LIKE 'SC 13%' OR form LIKE 'SCHEDULE 13%' THEN 'Large shareholder'
            WHEN form LIKE '424B%' OR form LIKE 'S-%' OR form LIKE 'F-%' OR form = 'FWP' THEN 'Offer of securities'
            ELSE 'Other' END AS kind,
       form LIKE '%/A' AS is_correction, filed_on, reported_on, description, filing_url
FROM filings
"""

# One row for each number in a report of events. Before August 2004 there were other numbers, and they are left out.
EVENT_FACT_SQL = """
WITH split AS (
    SELECT * EXCLUDE (items), trim(unnest(string_split(items, ','))) AS item_code
    FROM filings WHERE form IN ('8-K', '8-K/A') AND items IS NOT NULL
)
SELECT DISTINCT company_id, accession, item_code, filed_on, reported_on, form LIKE '%/A' AS is_correction, filing_url
FROM split WHERE regexp_full_match(item_code, '\\d\\.\\d\\d')
"""

# A number that is not on our list gets into the dimension all the same.
DIM_EVENT_SQL = """
SELECT coalesce(k.item_code, e.item_code) AS item_code, coalesce(k.event, 'Item ' || e.item_code) AS event,
       coalesce(k.kind, 'Other') AS kind, coalesce(k.is_warning, false) AS is_warning
FROM known_events k FULL JOIN (SELECT DISTINCT item_code FROM events) e USING (item_code)
"""

LARGEST_SQL = """
SELECT company_id FROM figures WHERE concept IN ('Revenues', 'RevenuesNetOfInterestExpense',
    'RevenueFromContractWithCustomerExcludingAssessedTax', 'RevenueFromContractWithCustomerIncludingAssessedTax')
GROUP BY company_id ORDER BY max(amount) DESC, company_id LIMIT {n}
"""
