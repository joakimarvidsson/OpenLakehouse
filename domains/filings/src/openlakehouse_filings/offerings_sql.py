"""SQL of the private offerings (ADR-0196). Names in braces are tables."""

from __future__ import annotations

# The industries that Form D offers, in the groups of the form.
SECTORS = {
    "Funds": ("Pooled Investment Fund",),
    "Finance": (
        "Commercial Banking",
        "Insurance",
        "Investing",
        "Investment Banking",
        "Other Banking and Financial Services",
    ),
    "Energy": (
        "Coal Mining",
        "Electric Utilities",
        "Energy Conservation",
        "Environmental Services",
        "Oil and Gas",
        "Other Energy",
    ),
    "Health care": (
        "Biotechnology",
        "Health Insurance",
        "Hospitals and Physicians",
        "Pharmaceuticals",
        "Other Health Care",
    ),
    "Real estate": ("Commercial", "Construction", "REITS and Finance", "Residential", "Other Real Estate"),
    "Technology": ("Computers", "Telecommunications", "Other Technology"),
    "Travel": ("Airlines and Airports", "Lodging and Conventions", "Tourism and Travel Services", "Other Travel"),
    "Agriculture": ("Agriculture",),
    "Business services": ("Business Services",),
    "Manufacturing": ("Manufacturing",),
    "Restaurants": ("Restaurants",),
    "Retailing": ("Retailing",),
    "Other": ("Other",),
}
_ROWS = ", ".join(f"('{name}', '{sector}')" for sector, names in SECTORS.items() for name in names)
INDUSTRY_SQL = (
    "SELECT industry, sector, CASE sector WHEN 'Funds' THEN 'Funds' ELSE 'Companies' END AS who "
    f"FROM (VALUES {_ROWS}) t(industry, sector) ORDER BY industry"
)


def _date(column: str) -> str:
    """The files write 11-SEP-2026 or 2026-09-11."""
    c = f"trim({column})"
    return f"coalesce(try_strptime({c}, '%d-%b-%Y'), try_strptime(left({c}, 10), '%Y-%m-%d'))::DATE"


def _number(column: str) -> str:
    return f"try_cast(trim({column}) AS DOUBLE)"


def _yes(column: str) -> str:
    return f"coalesce(lower(trim({column})) = 'true', false)"


# The number that the SEC gives an offering (021-...) is the same in the first notice and in all later ones.
REPORT_SQL = f"""
WITH issuers AS (
  SELECT accessionnumber, lpad(trim(cik), 10, '0') AS company_id, trim(entityname) AS company,
    nullif(trim(city), '') AS city, upper(trim(stateorcountry)) AS place, nullif(trim(entitytype), '') AS legal_form,
    try_cast(yearofinc_value_entered AS INTEGER) AS founded_year
  FROM {{issuers}}
  QUALIFY row_number() OVER (PARTITION BY accessionnumber
    ORDER BY upper(is_primaryissuer_flag) = 'YES' DESC, _ingested_at DESC, cik) = 1
), offerings AS (
  SELECT * FROM {{offerings}}
  QUALIFY row_number() OVER (PARTITION BY accessionnumber ORDER BY _ingested_at DESC) = 1
), typed AS (
  SELECT r.accessionnumber AS accession, r.quarter,
    coalesce(nullif(trim(r.file_num), ''), r.accessionnumber) AS offering_id,
    {_date("r.filing_date")} AS filed_on, upper(trim(r.submissiontype)) LIKE '%/A' AS is_amendment,
    company_id, company, city, place, legal_form,
    CASE WHEN founded_year BETWEEN 1600 AND 2100 THEN founded_year END AS founded_year,
    coalesce(nullif(trim(o.industrygrouptype), ''), 'Other') AS industry,
    nullif(trim(o.investmentfundtype), '') AS fund_kind,
    CASE WHEN o.revenuerange NOT IN ('Decline to Disclose', 'Not Applicable') THEN o.revenuerange END AS revenue,
    CASE WHEN o.federalexemptions_items_list LIKE '%06c%' THEN '506(c)'
      WHEN o.federalexemptions_items_list LIKE '%06b%' THEN '506(b)'
      WHEN o.federalexemptions_items_list LIKE '%06%' THEN '506'
      WHEN o.federalexemptions_items_list LIKE '%05%' THEN '505'
      WHEN o.federalexemptions_items_list LIKE '%04%' THEN '504' ELSE 'Other' END AS rule,
    {_date("o.sale_date")} AS first_sale_on,
    nullif(concat_ws(', ', CASE WHEN {_yes("o.ispooledinvestmentfundtype")} THEN 'Fund' END,
      CASE WHEN {_yes("o.isequitytype")} THEN 'Shares' END, CASE WHEN {_yes("o.isdebttype")} THEN 'Debt' END,
      CASE WHEN {_yes("o.isoptiontoacquiretype")} THEN 'Options' END), '') AS securities,
    {_yes("o.isbusinesscombinationtrans")} AS is_merger,
    {_number("o.totalofferingamount")} AS offered_usd, {_number("o.totalamountsold")} AS sold_usd,
    {_number("o.minimuminvestmentaccepted")} AS minimum_usd,
    try_cast({_number("o.totalnumberalreadyinvested")} AS BIGINT) AS investors,
    {_number("o.salescomm_dollaramount")} AS commissions_usd,
    upper(trim(r.testorlive)) AS live, o.accessionnumber IS NOT NULL AS has_offering, r._batch_id, r._ingested_at
  FROM {{reports}} r LEFT JOIN issuers USING (accessionnumber) LEFT JOIN offerings o USING (accessionnumber)
  QUALIFY row_number() OVER (PARTITION BY r.accessionnumber ORDER BY r._ingested_at DESC) = 1
)
SELECT *, to_json({{{{'accession': accession, 'company_id': company_id, 'filed_on': filed_on, 'sold_usd': sold_usd,
    'industry': industry}}}}) AS record, CASE
  WHEN live <> 'LIVE' THEN 'a test'
  WHEN company_id IS NULL OR company IS NULL THEN 'nobody named'
  WHEN NOT has_offering THEN 'no offering'
  WHEN filed_on IS NULL THEN 'no date'
  WHEN sold_usd IS NULL THEN 'no amount sold'
  WHEN sold_usd < 0 OR offered_usd < 0 THEN 'an amount below zero'
  WHEN industry NOT IN (SELECT industry FROM ({INDUSTRY_SQL})) THEN 'an unknown industry'
END AS reason
FROM typed
"""

# A notice says what was sold since the start of the offering, so later ones must not be added to earlier ones.
# 1. What a notice adds (raised_usd) is what was sold beyond the most that any earlier notice of the offering said. If
#    the first notice was not loaded, or came more than a year after the first sale, nobody knows how much is new.
# 2. An amount is doubtful if the next notice has less than a tenth of it, or if it is larger than any private offering,
#    or if a fund goes from less than a billion to more than 100 billion at once: some write thousands too many.
# 3. Funds of one family report the same money several times: the same large amount, kind and city in the same quarter.
FACT_SQL = """
WITH place AS (
  SELECT r.* EXCLUDE (place), s.state_code, coalesce(s.state, p.province) AS state, s.region,
    CASE WHEN s.state_code IS NOT NULL THEN 'United States' WHEN p.code IS NOT NULL THEN 'Canada' ELSE c.country END
      AS country, i.sector, i.who
  FROM reports r JOIN industries i USING (industry) LEFT JOIN states s ON s.state_code = r.place
  LEFT JOIN provinces p ON p.code = r.place LEFT JOIN countries c ON c.code = r.place
), judged AS (
  SELECT *, coalesce(sold_usd > 1e6 AND lead(sold_usd) OVER w < sold_usd / 10, false)
    OR coalesce(who = 'Funds' AND sold_usd > 1e11 AND lag(sold_usd) OVER w < 1e9, false)
    OR sold_usd > CASE who WHEN 'Funds' THEN 1e12 ELSE 2e11 END AS is_doubtful
  FROM place WINDOW w AS (PARTITION BY offering_id ORDER BY filed_on, accession)
), added AS (
  SELECT *, max(sold_usd) FILTER (WHERE NOT is_doubtful) OVER before AS most_before,
    count(*) OVER before AS earlier
  FROM judged WINDOW before AS (PARTITION BY offering_id ORDER BY filed_on, accession
    ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING)
)
SELECT accession, offering_id, filed_on, company_id, company, city, state_code, state, region, country, who, sector,
  industry, fund_kind, rule, securities, first_sale_on, offered_usd, sold_usd,
  CASE WHEN is_doubtful OR (earlier = 0 AND (is_amendment OR first_sale_on < filed_on - 365)) THEN NULL
    ELSE greatest(sold_usd - coalesce(most_before, 0), 0) END AS raised_usd,
  investors, minimum_usd, commissions_usd, revenue, legal_form, founded_year, is_amendment, is_merger, is_doubtful,
  sold_usd >= 1e8 AND row_number() OVER (
    PARTITION BY sold_usd, who, upper(city), date_trunc('quarter', filed_on) ORDER BY filed_on, accession) > 1
    AND count(DISTINCT company_id) OVER (
      PARTITION BY sold_usd, who, upper(city), date_trunc('quarter', filed_on)) > 1 AS is_repeat
FROM added ORDER BY filed_on, accession
"""

OFFERING_SQL = """
SELECT * EXCLUDE (accession, raised_usd, is_amendment, filed_on, min_filed, raised), min_filed AS first_filed_on,
  filed_on AS last_filed_on, raised AS raised_usd
FROM (
  SELECT *, min(filed_on) OVER o AS min_filed, count(*) OVER o AS notices, sum(raised_usd) OVER o AS raised
  FROM fact WINDOW o AS (PARTITION BY offering_id)
) QUALIFY row_number() OVER (PARTITION BY offering_id ORDER BY filed_on DESC, accession DESC) = 1
ORDER BY offering_id
"""

ISSUER_SQL = """
SELECT company_id, arg_max(company, k) AS name, arg_max(who, k) AS who, arg_max(industry, k) AS industry,
  arg_max(city, k) AS city, arg_max(state_code, k) AS state_code, arg_max(state, k) AS state,
  arg_max(region, k) AS region, arg_max(country, k) AS country, arg_max(legal_form, k) AS legal_form,
  arg_max(founded_year, k) AS founded_year, count(DISTINCT offering_id) AS offerings, sum(raised_usd) AS raised_usd,
  max(filed_on) AS last_filed_on
FROM (SELECT *, (filed_on, accession) AS k FROM fact) GROUP BY company_id ORDER BY company_id
"""

# Later notices have more known amounts the more quarters are loaded before them, and those of money market funds count
# money that comes and goes. So they stand apart: only the money of first notices compares between months.
_SUMS = """count(*) FILTER (WHERE NOT is_amendment) AS new_offerings, count(*) AS notices,
  count(DISTINCT company_id) AS issuers,
  coalesce(sum(raised_usd) FILTER (WHERE NOT is_repeat AND NOT is_merger AND NOT is_amendment), 0) AS raised_usd,
  coalesce(sum(raised_usd) FILTER (WHERE NOT is_repeat AND NOT is_merger AND is_amendment), 0) AS added_later_usd,
  count(*) FILTER (WHERE raised_usd IS NULL) AS notices_without_amount"""

MONTH_SQL = f"""
SELECT last_day(filed_on) AS month_end, industry, any_value(sector) AS sector, any_value(who) AS who, {_SUMS}
FROM fact GROUP BY ALL ORDER BY month_end, industry
"""

STATE_MONTH_SQL = f"""
SELECT last_day(filed_on) AS month_end, state_code, who, any_value(state) AS state, any_value(region) AS region, {_SUMS}
FROM fact WHERE state_code IS NOT NULL GROUP BY ALL ORDER BY month_end, state_code, who
"""
