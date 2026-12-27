"""The SQL of the loans pipeline. ``{loans}`` and the like are table names; ``$part`` is replaced by the steps, because
the engine that reads the lakehouse takes no parameters."""

from __future__ import annotations

# The two programs spell the status in their own way.
OUTCOMES = {
    "P I F": "paid in full",
    "PIF": "paid in full",
    "CHGOFF": "charged off",
    "EXEMPT": "being repaid",  # the SBA does not say more about loans that are still running
    "CANCLD": "cancelled",
    "COMMIT": "not paid out",
    "NOT FUNDED": "not paid out",
    "CLOSED": "closed",  # 282 old loans of the 504 program
}
_CASES = " ".join(f"WHEN '{theirs}' THEN '{ours}'" for theirs, ours in OUTCOMES.items())
# The first two digits of the industry code.
SECTORS = {
    "11": "Farming, forestry and fishing",
    "21": "Mining, oil and gas",
    "22": "Utilities",
    "23": "Construction",
    "31": "Manufacturing",
    "32": "Manufacturing",
    "33": "Manufacturing",
    "42": "Wholesale",
    "44": "Retail",
    "45": "Retail",
    "48": "Transport and storage",
    "49": "Transport and storage",
    "51": "Information and media",
    "52": "Finance and insurance",
    "53": "Property and rental",
    "54": "Professional services",
    "55": "Holding companies",
    "56": "Office and cleaning services",
    "61": "Education",
    "62": "Health and social care",
    "71": "Arts, sport and recreation",
    "72": "Hotels and restaurants",
    "81": "Repair, personal and other services",
    "92": "Public administration",
}
_SECTORS = " ".join(f"WHEN '{code}' THEN '{name}'" for code, name in SECTORS.items())


def _flag(column: str) -> str:
    return f"CASE upper(trim({column})) WHEN 'Y' THEN true WHEN 'N' THEN false END"


SILVER_SQL = f"""
WITH typed AS (
    SELECT part, program, try_cast(as_of AS DATE) AS as_of, trim(lender_id) AS lender_id,
           nullif(trim(lender_name), '') AS lender_name, trim(lender_city) AS lender_city,
           nullif(trim(lender_state), '') AS lender_state, try_cast(lender_fdic_number AS BIGINT) AS bank_id,
           try_cast(lender_ncua_number AS BIGINT) AS credit_union_id, nullif(trim(partner_name), '') AS partner_name,
           try_cast(partner_amount AS DOUBLE) AS partner_amount_usd, try_cast(amount AS DOUBLE) AS amount_usd,
           try_cast(guaranteed_amount AS DOUBLE) AS guaranteed_usd, try_cast(approval_date AS DATE) AS approved_on,
           try_cast(fiscal_year AS INTEGER) AS fiscal_year,
           try_cast(first_disbursement_date AS DATE) AS first_paid_out_on, trim(processing_method) AS processing_method,
           -- 0 and two rates of 30 and 56 percent are typing errors: the SBA caps the rate below 20
           CASE WHEN try_cast(interest_rate AS DOUBLE) BETWEEN 0.01 AND 25 THEN interest_rate::DOUBLE END
               AS interest_rate_pct,
           CASE interest_kind WHEN 'V' THEN 'variable' WHEN 'F' THEN 'fixed' END AS interest_kind,
           nullif(try_cast(term_months AS DOUBLE)::INTEGER, 0) AS term_months,
           CASE WHEN regexp_full_match(trim(naics_code), '[0-9]{{6}}') THEN trim(naics_code) END AS industry_code,
           nullif(trim(replace(naics_description, '"', '')), '') AS industry,
           nullif(trim(franchise_code), '') AS franchise_code, nullif(trim(franchise_name), '') AS franchise,
           nullif(trim(project_county), '') AS county, nullif(trim(project_state), '') AS state_code,
           trim(congressional_district) AS congressional_district, lower(trim(business_type)) AS business_type,
           nullif(trim(business_age), 'Unanswered') AS business_age,
           CASE upper(trim(loan_status)) {_CASES} END AS outcome,
           try_cast(paid_in_full_date AS DATE) AS paid_in_full_on, try_cast(charge_off_date AS DATE) AS charged_off_on,
           try_cast(charge_off_amount AS DOUBLE) AS charged_off_usd, {_flag("revolver")} AS is_credit_line,
           try_cast(jobs_supported AS DOUBLE)::INTEGER AS jobs, {_flag("collateral")} AS has_collateral,
           coalesce({_flag("sold")}, false) AS is_resold, approval_date AS raw_date, amount AS raw_amount,
           loan_status AS raw_status, _batch_id, _ingested_at
    FROM batch
)
SELECT *, CASE
           WHEN as_of IS NULL THEN 'no date of the edition'
           WHEN approved_on IS NULL THEN 'no date'
           WHEN fiscal_year IS NULL OR fiscal_year <> year(approved_on + INTERVAL 3 MONTH) THEN 'another fiscal year'
           WHEN coalesce(amount_usd, 0) <= 0 THEN 'no amount'
           WHEN outcome IS NULL THEN 'unknown status'
           WHEN charged_off_usd IS NULL OR charged_off_usd < 0 THEN 'unreadable loss'
       END AS reason
FROM typed
"""

DIM_LENDER_SQL = """
SELECT lender_id, arg_max(lender_name, approved_on) AS lender_name, arg_max(lender_city, approved_on) AS city,
       arg_max(lender_state, approved_on) AS state_code,
       CASE WHEN max(bank_id) IS NOT NULL THEN 'bank' WHEN max(credit_union_id) IS NOT NULL THEN 'credit union'
            WHEN bool_and(program = '504') THEN 'certified development company' ELSE 'other lender' END AS kind,
       max(bank_id) AS bank_id, max(credit_union_id) AS credit_union_id,
       min(approved_on) AS first_loan_on, max(approved_on) AS last_loan_on
FROM {loans} WHERE lender_id IS NOT NULL GROUP BY 1 ORDER BY 1
"""

DIM_INDUSTRY_SQL = f"""
SELECT industry_code, coalesce(arg_max(industry, approved_on), 'NAICS ' || industry_code) AS industry,
       left(industry_code, 2) AS sector_code,
       CASE left(industry_code, 2) {_SECTORS} ELSE 'Other' END AS sector
FROM {{loans}} WHERE industry_code IS NOT NULL GROUP BY 1 ORDER BY 1
"""

LOAN_SQL = """
SELECT program, fiscal_year, approved_on, lender_id, industry_code, state_code, county, congressional_district,
       franchise_code, franchise, amount_usd, guaranteed_usd, partner_amount_usd, interest_rate_pct, interest_kind,
       term_months, processing_method, business_type, business_age, is_credit_line, has_collateral, jobs,
       outcome, outcome NOT IN ('cancelled', 'not paid out') AS is_paid_out, outcome = 'charged off' AS is_charged_off,
       first_paid_out_on, paid_in_full_on, charged_off_on, charged_off_usd, is_resold, as_of
FROM {loans} WHERE part = $part ORDER BY approved_on, lender_id
"""

# The same figures for every fact, so that a share means the same everywhere.
FIGURES = """
       count(*) AS loans, sum(amount_usd) AS amount_usd, count(*) FILTER (is_paid_out) AS paid_out,
       count(*) FILTER (outcome = 'paid in full') AS paid_in_full, count(*) FILTER (is_charged_off) AS charged_off,
       round(100.0 * count(*) FILTER (is_charged_off) / nullif(count(*) FILTER (is_paid_out), 0), 2) AS charged_off_pct,
       coalesce(sum(charged_off_usd), 0) AS charged_off_usd,
       round(100.0 * sum(charged_off_usd) / nullif(sum(amount_usd) FILTER (is_paid_out), 0), 2) AS loss_pct,
       round(avg(amount_usd), 0) AS avg_amount_usd, round(avg(interest_rate_pct), 2) AS avg_interest_rate_pct,
       sum(jobs) AS jobs
"""


def fact(keys: str, where: str = "true") -> str:
    return f"SELECT {keys}, {FIGURES} FROM {{fct_loan}} WHERE {where} GROUP BY ALL ORDER BY ALL"  # noqa: S608


# name: the query, and whether every loan is in it
FACTS: dict[str, tuple[str, str]] = {
    "fct_year": (fact("program, fiscal_year"), "true"),
    "fct_state_year": (fact("program, state_code, fiscal_year", "state_code IS NOT NULL"), "state_code IS NOT NULL"),
    "fct_industry_year": (
        fact("program, industry_code, fiscal_year", "industry_code IS NOT NULL"),
        "industry_code IS NOT NULL",
    ),
    "fct_lender_year": (fact("program, lender_id, fiscal_year", "lender_id IS NOT NULL"), "lender_id IS NOT NULL"),
    "fct_franchise": (
        "SELECT franchise_code, arg_max(franchise, approved_on) AS franchise, min(fiscal_year) AS first_year, "  # noqa: S608
        f"max(fiscal_year) AS last_year, {FIGURES} FROM {{fct_loan}} WHERE franchise_code IS NOT NULL "
        "GROUP BY 1 ORDER BY 1",
        "franchise_code IS NOT NULL",
    ),
}

# How many loans of a fiscal year had failed 1, 2, 3 ... years after their approval. A year is only there once all of
# its loans are that old: otherwise the newest ones would look safer than they are.
AGE_SQL = """
WITH years AS (
    SELECT program, fiscal_year, count(*) FILTER (is_paid_out) AS paid_out, max(as_of) AS as_of
    FROM {fct_loan} GROUP BY ALL
), failed AS (
    SELECT program, fiscal_year, date_sub('year', approved_on, charged_off_on) + 1 AS age,
           count(*) AS charged_off
    FROM {fct_loan} WHERE is_charged_off AND charged_off_on IS NOT NULL GROUP BY ALL
), ages AS (
    SELECT y.*, unnest(range(1, 41)) AS age FROM years y
)
SELECT a.program, a.fiscal_year, a.age::INTEGER AS years_after_approval, a.paid_out,
       sum(coalesce(f.charged_off, 0)) OVER w AS charged_off,
       round(100.0 * sum(coalesce(f.charged_off, 0)) OVER w / a.paid_out, 2) AS charged_off_pct
FROM ages a LEFT JOIN failed f USING (program, fiscal_year, age)
WHERE a.paid_out > 0 AND make_date(a.fiscal_year, 9, 30) + to_years(a.age::INTEGER) <= a.as_of
WINDOW w AS (PARTITION BY a.program, a.fiscal_year ORDER BY a.age)
ORDER BY 1, 2, 3
"""
