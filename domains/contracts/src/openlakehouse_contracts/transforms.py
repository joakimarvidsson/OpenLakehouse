"""The SQL of the contracts pipeline, for DuckDB. Kept apart from the steps, so that tests can run it alone."""

from __future__ import annotations

import re


def written(name: str) -> str:
    """A name in capitals as people write it: KOREA, SOUTH is Korea, South."""
    title = re.sub(r"[^\W\d_]+", lambda word: word[0].capitalize(), name)
    return re.sub(r"(?<= )(And|Da|Of|(?<!, )The)\b", lambda word: word[0].lower(), title.replace("'S", "'s"))


# A year's newest rows count. The site can name one code twice, such as a company with two names: both rows count.
SILVER_SQL = """
WITH newest AS (
    SELECT * FROM batch QUALIFY _ingested_at = max(_ingested_at) OVER (PARTITION BY fiscal_year)
), typed AS (
    SELECT dataset, try_cast(fiscal_year AS INTEGER) AS fiscal_year, trim(code) AS code,
           coalesce(trim(name), '') AS name, try_cast(amount AS DOUBLE) AS amount_usd,
           try_cast(population AS BIGINT) AS population, amount AS raw_amount, _batch_id, _ingested_at
    FROM newest
)
SELECT *, CASE
    WHEN amount_usd IS NULL OR NOT isfinite(amount_usd) THEN 'not a number'
    WHEN code IS NULL THEN 'no code'
    WHEN dataset = 'month' AND NOT coalesce(try_cast(code AS INTEGER) BETWEEN 1 AND 12, false) THEN 'unknown month'
    WHEN dataset IN ('state', 'medicaid') AND NOT regexp_full_match(code, '[A-Z]{2}') THEN 'unknown state'
    WHEN dataset <> 'month' AND name = '' THEN 'no name'
END AS reason FROM typed
"""

# ``sums`` has one row for each dataset, year and code. ``years`` has the total of each fiscal year. The armed forces
# publish 90 days late, so a year is whole 90 days after its end. ``late`` are agencies with more than 5% of the year
# before that have less than a tenth of it now: they have not published, and without them a year looks like a cut. The
# Department of Health, with two thirds of all grants, had published nearly nothing for 2026 three months after its end.
SUMS_SQL = """
CREATE TABLE sums AS
SELECT dataset, fiscal_year, code, sum(amount_usd) AS amount_usd, arg_max(name, abs(amount_usd)) AS name,
       max(population) AS population
FROM observations GROUP BY ALL;
CREATE TABLE late AS
SELECT p.fiscal_year + 1 AS fiscal_year, string_agg(p.name, ', ' ORDER BY p.amount_usd DESC) AS agencies
FROM (SELECT *, sum(amount_usd) OVER (PARTITION BY fiscal_year) AS total_usd FROM sums WHERE dataset = 'agency') p
LEFT JOIN sums s ON s.dataset = 'agency' AND s.code = p.code AND s.fiscal_year = p.fiscal_year + 1
WHERE p.amount_usd > 0.05 * p.total_usd AND coalesce(s.amount_usd, 0) < 0.1 * p.amount_usd
    AND p.fiscal_year + 1 IN (SELECT fiscal_year FROM sums)
GROUP BY 1;
CREATE TABLE years AS
SELECT fiscal_year, sum(amount_usd) FILTER (dataset = 'month') AS total_usd,
       sum(amount_usd) FILTER (dataset = 'agency') AS agencies_usd,
       sum(amount_usd) FILTER (dataset = 'state') AS states_usd,
       sum(amount_usd) FILTER (dataset = 'country') AS countries_usd,
       sum(amount_usd) FILTER (dataset = 'country' AND code = 'USA') AS usa_usd,
       max(make_date(fiscal_year, 9, 30) + 90 < CAST(timezone('UTC', _ingested_at) AS DATE))
           AND fiscal_year NOT IN (SELECT fiscal_year FROM late) AS is_complete
FROM observations GROUP BY 1;
CREATE TABLE changes AS
SELECT s.*, y.is_complete, CASE WHEN y.total_usd > 0 THEN round(100 * s.amount_usd / y.total_usd, 4) END AS share_pct,
       CASE WHEN y.is_complete AND p.amount_usd > 0 THEN round(100 * (s.amount_usd / p.amount_usd - 1), 2) END
           AS change_1y_pct
FROM sums s JOIN years y USING (fiscal_year)
LEFT JOIN sums p ON p.dataset = s.dataset AND p.code = s.code AND p.fiscal_year = s.fiscal_year - 1;
"""

# Two figures of the site for the same year have to be equal: about 1% may have no place or no agency.
CHECKS_SQL = """
SELECT count(*), count_if(NOT coalesce(abs(agencies_usd - total_usd) <= 0.01 * abs(total_usd), false)),
       count_if(NOT coalesce(abs(countries_usd - total_usd) <= 0.02 * abs(total_usd), false)
                OR NOT coalesce(abs(states_usd - usa_usd) <= 0.02 * abs(usa_usd), false))
FROM years WHERE total_usd > 0
"""

# The sums of one programme by state have to be what the list of programmes says of it.
PROGRAM_CHECK_SQL = """
SELECT count(*) FROM (
    SELECT coalesce(sum(amount_usd) FILTER (dataset = $part), 0) AS by_state,
           coalesce(sum(amount_usd) FILTER (dataset = 'program' AND code = $code), 0) AS listed
    FROM sums GROUP BY fiscal_year
) WHERE abs(by_state - listed) > 0.02 * abs(listed)
"""

_NAMED = (
    "SELECT code, arg_max(name, fiscal_year) AS name, min(fiscal_year) AS first_year, max(fiscal_year) AS last_year"
)

DIM_PLACE_SQL = f"""
WITH named AS (
    {_NAMED}, dataset, arg_max(population, fiscal_year) AS population
    FROM sums WHERE dataset = 'state' OR (dataset = 'country' AND code <> 'USA') GROUP BY dataset, code
)
SELECT CASE dataset WHEN 'state' THEN 'US-' || code ELSE code END AS place_code,
       written(name) AS place_name,
       CASE WHEN dataset = 'country' THEN 'country' WHEN list_contains($territories, code) THEN 'territory'
            ELSE 'state' END AS kind,
       CASE dataset WHEN 'state' THEN code END AS state_code,
       CASE dataset WHEN 'state' THEN 'USA' ELSE code END AS country_code, population, first_year, last_year
FROM named ORDER BY 1
"""

DIM_INDUSTRY_SQL = f"""
SELECT code AS industry_code, name AS industry_name, k.sector, first_year, last_year
FROM ({_NAMED} FROM sums WHERE dataset = 'industry' GROUP BY code) n LEFT JOIN sectors k ON k.prefix = n.code[1:2]
ORDER BY 1
"""

# Large companies are registered many times, once for each plant, with their name written in several ways.
DIM_COMPANY_SQL = rf"""
SELECT code AS uei, name AS registered_name,
       trim(regexp_replace(regexp_replace(regexp_replace(upper(name), '[.,]', '', 'g'), '^THE ', ''),
           '( (INCORPORATED|INC|CORPORATION|CORP|COMPANY|CO|LLC|LLP|LP|LTD|LIMITED|&))+$', '')) AS company,
       first_year, last_year
FROM ({_NAMED} FROM sums WHERE dataset = 'company' GROUP BY code) ORDER BY 1
"""


def fact_sql(dataset: str, key: str) -> str:
    return (
        f"SELECT code AS {key}, fiscal_year, amount_usd, share_pct, change_1y_pct, is_complete "  # noqa: S608
        f"FROM changes WHERE dataset = '{dataset}' ORDER BY 1, 2"
    )


FACT_PLACE_SQL = """
SELECT CASE dataset WHEN 'state' THEN 'US-' || code ELSE code END AS place_code, fiscal_year, amount_usd, share_pct,
       CASE WHEN population > 0 THEN round(amount_usd / population, 2) END AS usd_per_person, change_1y_pct, is_complete
FROM changes WHERE dataset = 'state' OR (dataset = 'country' AND code <> 'USA') ORDER BY 1, 2
"""

# Medicaid, the health insurance for people with low incomes, is more than half of all grants, and hides the others.
FACT_GRANTS_PLACE_SQL = """
SELECT CASE c.dataset WHEN 'state' THEN 'US-' || c.code ELSE c.code END AS place_code, c.fiscal_year, c.amount_usd,
       c.share_pct, CASE WHEN c.population > 0 THEN round(c.amount_usd / c.population, 2) END AS usd_per_person,
       CASE c.dataset WHEN 'state' THEN coalesce(m.amount_usd, 0) END AS medicaid_usd,
       c.amount_usd - coalesce(m.amount_usd, 0) AS other_usd,
       CASE WHEN c.population > 0 THEN round((c.amount_usd - coalesce(m.amount_usd, 0)) / c.population, 2) END
           AS other_usd_per_person,
       c.change_1y_pct, c.is_complete
FROM changes c LEFT JOIN sums m
    ON c.dataset = 'state' AND m.dataset = 'medicaid' AND m.code = c.code AND m.fiscal_year = c.fiscal_year
WHERE c.dataset = 'state' OR (c.dataset = 'country' AND c.code <> 'USA') ORDER BY 1, 2
"""


def ranked_sql(dataset: str, key: str) -> str:
    return (
        f"SELECT code AS {key}, fiscal_year, amount_usd, share_pct, CAST(rank() OVER (PARTITION BY fiscal_year "  # noqa: S608
        f"ORDER BY amount_usd DESC) AS INTEGER) AS size_rank, change_1y_pct, is_complete "
        f"FROM changes WHERE dataset = '{dataset}' ORDER BY 1, 2"
    )


def dim_sql(dataset: str, key: str, label: str) -> str:
    return (
        f"SELECT code AS {key}, name AS {label}, first_year, last_year "  # noqa: S608
        f"FROM ({_NAMED} FROM sums WHERE dataset = '{dataset}' GROUP BY code) ORDER BY 1"
    )


# Month 1 of a fiscal year is October of the calendar year before.
FACT_MONTH_SQL = """
WITH months AS (
    SELECT CAST(make_date(fiscal_year - 1, 10, 1) + to_months(CAST(code AS INTEGER) - 1) AS DATE) AS month,
           fiscal_year, amount_usd
    FROM sums WHERE dataset = 'month'
)
SELECT month, fiscal_year, amount_usd, sum(amount_usd) OVER (PARTITION BY fiscal_year ORDER BY month) AS so_far_usd,
       last_day(month) + 90 < $loaded AND fiscal_year NOT IN (SELECT fiscal_year FROM late) AS is_complete
FROM months WHERE month <= $loaded ORDER BY 1
"""
