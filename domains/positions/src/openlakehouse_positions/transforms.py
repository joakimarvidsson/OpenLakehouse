"""The SQL of the positions pipeline, for DuckDB. Kept apart from the steps, so that tests can run it alone."""

from __future__ import annotations

NUMBERS = (
    "open_interest",
    "noncommercial_long",
    "noncommercial_short",
    "noncommercial_spread",
    "commercial_long",
    "commercial_short",
    "small_long",
    "small_short",
)
_LONG = "noncommercial_long + noncommercial_spread + commercial_long + small_long"
_SHORT = "noncommercial_short + noncommercial_spread + commercial_short + small_short"

# Markets that the CFTC adds up from contracts of several sizes are rounded, so their parts can be off by a few.
SILVER_SQL = f"""
WITH typed AS (
    SELECT trim(market_code) AS market_code, try_cast(try_cast(report_date AS TIMESTAMP) AS DATE) AS report_date,
           report_date AS raw_date, trim(market_and_exchange) AS market_and_exchange, trim(commodity) AS commodity,
           trim(subgroup) AS subgroup, trim(group_name) AS group_name, trim(contract_units) AS contract_units,
           {", ".join(f"try_cast({c} AS BIGINT) AS {c}" for c in NUMBERS)},
           try_cast(traders AS BIGINT) AS traders, _batch_id, _ingested_at
    FROM batch
), newest AS (
    SELECT *, row_number() OVER (
        PARTITION BY market_code, coalesce(report_date::VARCHAR, raw_date) ORDER BY _ingested_at DESC
    ) AS rn FROM typed
)
SELECT * EXCLUDE (rn), CASE
    WHEN market_code IS NULL OR report_date IS NULL THEN 'missing market or day'
    WHEN market_and_exchange IS NULL THEN 'missing name'
    WHEN {" OR ".join(f"{c} IS NULL" for c in NUMBERS)} THEN 'missing number'
    WHEN least({", ".join(NUMBERS)}) < 0 THEN 'negative number'
    WHEN greatest(abs({_LONG} - open_interest), abs({_SHORT} - open_interest)) > 5 THEN 'the parts do not add up'
END AS reason FROM newest WHERE rn = 1
"""

# Three years is the usual span to compare positions with. Under 50 reports there is too little to compare.
FACT_SQL = """
WITH net AS (
    SELECT *, noncommercial_long - noncommercial_short AS noncommercial_net,
           commercial_long - commercial_short AS commercial_net, small_long - small_short AS small_net,
           (noncommercial_long - noncommercial_short) / nullif(open_interest, 0) AS noncommercial_net_share
    FROM positions
), compared AS (
    SELECT *, lag(report_date) OVER w AS previous_report,
           open_interest - lag(open_interest) OVER w AS open_interest_change,
           noncommercial_net - lag(noncommercial_net) OVER w AS noncommercial_net_change,
           min(noncommercial_net_share) OVER span AS lowest, max(noncommercial_net_share) OVER span AS highest,
           count(noncommercial_net_share) OVER span AS n
    FROM net
    WINDOW w AS (PARTITION BY market_code ORDER BY report_date),
           span AS (PARTITION BY market_code ORDER BY report_date
                    RANGE BETWEEN INTERVAL 3 YEARS PRECEDING AND CURRENT ROW)
)
SELECT market_code, report_date, open_interest, traders, noncommercial_long, noncommercial_short, noncommercial_spread,
       commercial_long, commercial_short, small_long, small_short, noncommercial_net, commercial_net, small_net,
       noncommercial_net_share,
       CASE WHEN report_date - previous_report <= 14 THEN open_interest_change END AS open_interest_change,
       CASE WHEN report_date - previous_report <= 14 THEN noncommercial_net_change END AS noncommercial_net_change,
       CASE WHEN n >= 50 THEN (noncommercial_net_share - lowest) / nullif(highest - lowest, 0) END AS range_3y
FROM compared
ORDER BY market_code, report_date
"""

# Names change over time, and the newest one counts. arg_max passes over reports without a value.
DIM_SQL = """
WITH named AS (
    SELECT *, regexp_extract(market_and_exchange, '^(.*?)[ -]* - (.*)$', 1) AS market,
           rtrim(regexp_extract(market_and_exchange, '^(.*) - (.*)$', 2), ' ,') AS exchange
    FROM positions
)
SELECT market_code, coalesce(nullif(arg_max(market, report_date), ''), arg_max(market_and_exchange, report_date))
           AS market_name,
       nullif(arg_max(exchange, report_date), '') AS exchange, arg_max(commodity, report_date) AS commodity,
       coalesce(arg_max(group_name, report_date), 'NOT CLASSIFIED') AS commodity_group,
       coalesce(arg_max(subgroup, report_date), 'NOT CLASSIFIED') AS commodity_subgroup,
       arg_max(contract_units, report_date) AS contract_units,
       contains(lower(arg_max(market_and_exchange, report_date)), 'consolidated') AS is_consolidated,
       min(report_date) AS first_report, max(report_date) AS last_report, count(*) AS reports,
       max(report_date) = (SELECT max(report_date) FROM positions) AS in_newest_report
FROM named GROUP BY market_code
ORDER BY market_code
"""
