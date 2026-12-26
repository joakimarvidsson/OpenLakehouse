"""The SQL of the bank pipeline, for DuckDB. Kept apart from the steps, so that tests can run it alone."""

from __future__ import annotations

_AMOUNTS = (
    "assets",
    "deposits",
    "domestic_deposits",
    "uninsured_deposits",
    "loans",
    "bad_loans",
    "securities",
    "held_at_cost",
    "held_at_market",
    "equity",
    "net_income",
)
_AS_IT_IS = ("equity_pct", "return_on_assets_pct", "interest_margin_pct", "employees", "offices")
_NUMBERS = (*_AMOUNTS, *_AS_IT_IS)

# Thousands of dollars become dollars.
SILVER_SQL = f"""
SELECT try_cast(bank_id AS BIGINT) AS bank_id, try_strptime(quarter_end, '%Y%m%d')::DATE AS quarter_end,
       bank_name, city, state_code,
       {", ".join(f"1000 * try_cast({c} AS DOUBLE) AS {c}_usd" for c in _AMOUNTS)},
       {", ".join(f"try_cast({c} AS DOUBLE) AS {c}" for c in _AS_IT_IS)},
       r.bank_id AS raw_id, r.quarter_end AS raw_period, r._batch_id, r._ingested_at,
       CASE WHEN try_cast(r.bank_id AS BIGINT) IS NULL THEN 'unreadable number of the bank'
            WHEN try_strptime(r.quarter_end, '%Y%m%d') IS NULL THEN 'unreadable quarter'
            WHEN {" OR ".join(f"(r.{c} IS NOT NULL AND try_cast(r.{c} AS DOUBLE) IS NULL)" for c in _NUMBERS)}
            THEN 'not a number'
            WHEN coalesce(try_cast(r.assets AS DOUBLE), 0) <= 0 THEN 'no assets'
            WHEN coalesce(try_cast(r.deposits AS DOUBLE), -1) < 0 OR try_cast(r.uninsured_deposits AS DOUBLE) < 0
            THEN 'impossible deposits' END AS reason
FROM financials r
"""  # noqa: S608 - names of columns, from above

# Some banks report but are not in the FDIC's list of banks. They get what their reports say about them.
BANKS_SQL = """
WITH listed AS (
    SELECT try_cast(bank_id AS BIGINT) AS bank_id, trim(bank_name) AS bank_name, active = '1' AS is_active,
           nullif(trim(city), '') AS city, nullif(trim(county), '') AS county, state_code,
           try_cast(latitude AS DOUBLE) AS lat, try_cast(longitude AS DOUBLE) AS lon,
           nullif(metro_area, '') AS metro_area, c.name AS bank_class, g.name AS regulator,
           nullif(specialization, '') AS specialization, nullif(trim(holding_company), '') AS holding_company,
           try_strptime(opened, '%m/%d/%Y')::DATE AS opened_on,
           try_strptime(insured, '%m/%d/%Y')::DATE AS insured_since,
           CASE WHEN closed NOT LIKE '%/9999' THEN try_strptime(closed, '%m/%d/%Y')::DATE END AS closed_on,
           try_cast(successor AS BIGINT) AS successor
    FROM banks b LEFT JOIN classes c ON c.code = b.class LEFT JOIN regulators g ON g.code = b.regulator
), reported AS (
    SELECT bank_id, arg_max(bank_name, quarter_end) AS bank_name, arg_max(city, quarter_end) AS city,
           arg_max(state_code, quarter_end) AS state_code, max(quarter_end) AS last_quarter
    FROM quarters WHERE reason IS NULL GROUP BY 1
), together AS (
    SELECT l.*, r.last_quarter FROM listed l LEFT JOIN reported r USING (bank_id)
    UNION ALL BY NAME
    SELECT r.*, false AS is_active FROM reported r ANTI JOIN listed USING (bank_id)
)
SELECT bank_id, bank_name, is_active, city, county, state_code,
       CASE WHEN lat BETWEEN -15 AND 72 AND lat <> 0 AND lon <> 0 THEN lat END AS latitude,
       CASE WHEN lat BETWEEN -15 AND 72 AND lat <> 0 AND lon <> 0 THEN lon END AS longitude,
       metro_area, bank_class, regulator, specialization, holding_company, opened_on, insured_since, closed_on,
       CASE WHEN successor <> bank_id AND successor > 0 AND NOT is_active THEN successor END AS successor_bank_id,
       last_quarter
FROM together
"""

# An empty name of the acquirer is a 0.
FAILURES_SQL = """
SELECT try_cast(f.failure_id AS BIGINT) AS failure_id, try_cast(f.bank_id AS BIGINT) AS bank_id,
       trim(f.bank_name) AS bank_name, trim(f.city) AS city, f.state_code,
       try_strptime(f.failed, '%m/%d/%Y')::DATE AS failed_on, lower(f.kind) AS kind, o.name AS how_resolved,
       nullif(nullif(trim(f.acquirer), ''), '0') AS acquirer,
       1000 * try_cast(f.assets AS DOUBLE) AS assets_usd, 1000 * try_cast(f.deposits AS DOUBLE) AS deposits_usd,
       1000 * try_cast(f.loss AS DOUBLE) AS loss_usd,
       f.failure_id AS raw_id, f.failed AS raw_period, f._batch_id, f._ingested_at,
       CASE WHEN try_cast(f.failure_id AS BIGINT) IS NULL THEN 'no number'
            WHEN try_strptime(f.failed, '%m/%d/%Y') IS NULL THEN 'unreadable day'
            WHEN lower(f.kind) NOT IN ('failure', 'assistance') OR f.kind IS NULL THEN 'neither failure nor assistance'
            WHEN o.name IS NULL THEN 'unknown outcome'
            WHEN (f.assets IS NOT NULL AND try_cast(f.assets AS DOUBLE) IS NULL)
              OR (f.deposits IS NOT NULL AND try_cast(f.deposits AS DOUBLE) IS NULL)
              OR (f.loss IS NOT NULL AND try_cast(f.loss AS DOUBLE) IS NULL) THEN 'not a number' END AS reason
FROM failures f LEFT JOIN outcomes o ON o.code = f.how
"""

STATES_SQL = """
SELECT state_code, replace(any_value(state_name), ' Of ', ' of ') AS state_name,
       coalesce(any_value(n.kind), 'state') AS kind, any_value(fdic_region) AS fdic_region
FROM banks LEFT JOIN no_states n ON n.code = state_code
WHERE state_code IS NOT NULL AND state_name IS NOT NULL GROUP BY 1
"""

DIM_BANK_SQL = """
SELECT b.bank_id, b.bank_name, b.city, b.county, b.state_code, s.state_name, b.* EXCLUDE (
           bank_id, bank_name, city, county, state_code, _batch_id, _ingested_at)
FROM banks b LEFT JOIN states s USING (state_code)
"""

# Only banks with more than a billion dollars say how much of their deposits is above the limit of the insurance: the
# others send a 0. What is held to maturity stands in the books at cost, so what it lost is seen only here.
QUARTER_SQL = """
SELECT bank_id, quarter_end, assets_usd, deposits_usd, domestic_deposits_usd,
       nullif(uninsured_deposits_usd, 0) AS uninsured_deposits_usd,
       round(100 * nullif(uninsured_deposits_usd, 0) / nullif(domestic_deposits_usd, 0), 3) AS uninsured_pct,
       loans_usd, bad_loans_usd, round(100 * bad_loans_usd / nullif(loans_usd, 0), 3) AS bad_loans_pct,
       securities_usd, held_at_cost_usd - held_at_market_usd AS hidden_loss_usd,
       round(100 * (held_at_cost_usd - held_at_market_usd) / CASE WHEN equity_usd > 0 THEN equity_usd END, 3)
           AS hidden_loss_pct_of_equity,
       equity_usd, round(100 * equity_usd / assets_usd, 3) AS equity_pct, net_income_usd, return_on_assets_pct,
       interest_margin_pct, employees::BIGINT AS employees, offices::BIGINT AS offices,
       round(100 * (deposits_usd / nullif(d.before_usd, 0) - 1), 3) AS deposits_change_1q_pct
FROM quarters q LEFT JOIN (
    SELECT bank_id, last_day(quarter_end + INTERVAL 3 MONTH) AS quarter_end, deposits_usd AS before_usd FROM quarters
) d USING (bank_id, quarter_end)
"""

FAILURE_SQL = """
SELECT failure_id, bank_id, bank_name, city, state_code, failed_on, kind, how_resolved, acquirer, assets_usd,
       deposits_usd, loss_usd, round(100 * loss_usd / nullif(assets_usd, 0), 3) AS loss_pct_of_assets
FROM failures
"""

# The FDIC divides the equity by the assets itself. Another figure would mean that a column is not what we think.
CHECKS_SQL = """
SELECT count(*), count(*) FILTER (abs(equity_pct - 100 * equity_usd / assets_usd) > 0.01),
       count(*) FILTER (bank_id NOT IN (SELECT bank_id FROM banks)),
       count(*) FILTER (domestic_deposits_usd > 1.001 * deposits_usd)
FROM quarters
"""
