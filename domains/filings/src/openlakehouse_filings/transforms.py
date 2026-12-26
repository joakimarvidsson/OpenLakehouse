"""The SQL of the filings pipeline, for DuckDB. Kept apart from the steps, so that tests can run it alone."""

from __future__ import annotations

# One row for each figure in Bronze: the newest delivery, typed, with the reason when it cannot be used.
FIGURES_SQL = """
WITH newest AS (
    SELECT *, row_number() OVER (PARTITION BY cik, concept, frame ORDER BY _ingested_at DESC) AS rn FROM batch
), typed AS (
    SELECT *, try_cast(cik AS BIGINT) AS cik_n, try_cast(value AS DOUBLE) AS v, frame LIKE '%I' AS at_day,
           try_cast(period_start AS DATE) AS d0, try_cast(period_end AS DATE) AS d1
    FROM newest WHERE rn = 1
)
SELECT lpad(CAST(cik_n AS VARCHAR), 10, '0') AS company_id, concept, unit, frame,
       CAST(substr(frame, 3, 4) AS INTEGER) AS calendar_year, d0 AS first_day, d1 AS last_day, v AS amount,
       trim(replace(entity_name, chr(160), ' ')) AS entity_name, loc, accession, _batch_id, _ingested_at,
       cik AS raw_cik, value AS raw_value,
       CASE WHEN cik_n IS NULL OR cik_n <= 0 THEN 'missing company'
            WHEN d1 IS NULL OR (NOT at_day AND d0 IS NULL) THEN 'unparseable period'
            WHEN v IS NULL OR NOT isfinite(v) THEN 'not a number'
            WHEN NOT at_day AND d1 - d0 NOT BETWEEN 340 AND 390 THEN 'not a whole year'
            WHEN unit = 'USD' AND abs(v) > 2e13 THEN 'more than any company has'
            WHEN unit <> 'USD' AND abs(v) > 1e6 THEN 'more than any share earns'
            WHEN concept = 'Assets' AND v < 0 THEN 'negative assets'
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
    SELECT company_id, arg_max(entity_name, last_day) FILTER (entity_name <> '') AS entity_name,
           arg_max(loc, last_day) FILTER (length(loc) > 1) AS loc,
           min(calendar_year) FILTER (frame NOT LIKE '%I') AS first_year,
           max(calendar_year) FILTER (frame NOT LIKE '%I') AS last_year
    FROM figures GROUP BY company_id
)
SELECT s.company_id, coalesce(c.name, s.entity_name, s.company_id) AS name, c.ticker, c.exchange, c.sic, c.industry,
       upper(c.city) AS city, c.postal_code, l.state_code, l.state, l.region,
       CASE WHEN l.state_code IS NOT NULL THEN 'US' ELSE split_part(s.loc, '-', 1) END AS country_code,
       c.incorporated_in, c.filer_category, s.first_year, s.last_year
FROM seen s LEFT JOIN companies c USING (company_id)
     LEFT JOIN states l ON coalesce(s.loc, 'US-' || c.address_state) = 'US-' || l.state_code
ORDER BY 1
"""

# Companies name their sales in different ways. The first of these that a company reports is used.
FACT_SQL = """
WITH yearly AS (
    SELECT company_id, calendar_year, max(first_day) AS first_day, max(last_day) AS last_day,
           coalesce(max(amount) FILTER (concept = 'Revenues'),
                    max(amount) FILTER (concept = 'RevenuesNetOfInterestExpense'),
                    max(amount) FILTER (concept = 'RevenueFromContractWithCustomerExcludingAssessedTax'),
                    max(amount) FILTER (concept = 'RevenueFromContractWithCustomerIncludingAssessedTax')) AS revenue,
           max(amount) FILTER (concept = 'OperatingIncomeLoss') AS operating_income,
           max(amount) FILTER (concept = 'NetIncomeLoss') AS net_income,
           max(amount) FILTER (concept = 'NetCashProvidedByUsedInOperatingActivities') AS operating_cash_flow,
           max(amount) FILTER (concept = 'ResearchAndDevelopmentExpense') AS research_and_development,
           max(amount) FILTER (concept = 'EarningsPerShareDiluted') AS earnings_per_share,
           arg_max(accession, last_day) AS accession
    FROM figures WHERE frame NOT LIKE '%I' GROUP BY company_id, calendar_year
), year_end AS (
    SELECT company_id, last_day, max(amount) FILTER (concept = 'Assets') AS assets,
           max(amount) FILTER (concept = 'StockholdersEquity') AS equity
    FROM figures WHERE frame LIKE '%I' GROUP BY company_id, last_day
)
SELECT y.company_id, y.calendar_year, y.first_day AS year_started_on, y.last_day AS year_ended_on, y.revenue,
       y.operating_income, y.net_income, y.operating_cash_flow, y.research_and_development, y.earnings_per_share,
       e.assets, e.equity,
       CASE WHEN y.revenue > 0 THEN y.net_income / y.revenue END AS net_margin,
       CASE WHEN p.revenue > 0 THEN y.revenue / p.revenue - 1 END AS revenue_growth,
       'https://www.sec.gov/Archives/edgar/data/' || CAST(CAST(y.company_id AS BIGINT) AS VARCHAR) || '/'
           || replace(y.accession, '-', '') || '/' AS filing_url
FROM yearly y LEFT JOIN year_end e ON e.company_id = y.company_id AND e.last_day = y.last_day
     LEFT JOIN yearly p ON p.company_id = y.company_id AND p.calendar_year = y.calendar_year - 1
ORDER BY y.calendar_year, y.company_id
"""

LARGEST_SQL = """
SELECT company_id FROM figures WHERE concept IN ('Revenues', 'RevenuesNetOfInterestExpense',
    'RevenueFromContractWithCustomerExcludingAssessedTax', 'RevenueFromContractWithCustomerIncludingAssessedTax')
GROUP BY company_id ORDER BY max(amount) DESC, company_id LIMIT {n}
"""
