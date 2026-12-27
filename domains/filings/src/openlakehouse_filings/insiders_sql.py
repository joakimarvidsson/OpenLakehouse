"""SQL of the trades of insiders (ADR-0195). Names in braces are tables."""

from __future__ import annotations

# The SEC's code of a trade: what we call it, and what it is. P and S are the two that a person decides on the day, at
# the price of the market. The others are mostly pay, tax and paperwork.
KINDS = {
    "P": ("Bought", "Bought at the market or from somebody"),
    "S": ("Sold", "Sold at the market or to somebody"),
    "A": ("Award", "Shares received from the company as pay"),
    "M": ("Exercise", "Shares received for options or other rights"),
    "F": ("Tax", "Shares kept by the company to pay a price or tax"),
    "G": ("Gift", "Shares given or received as a gift"),
    "D": ("Returned", "Shares given back to the company"),
    "C": ("Conversion", "Shares received for or changed into another security"),
    "J": ("Other", "Another reason, which the report explains"),
    "X": ("Exercise in the money", "Shares received for options with a gain"),
    "O": ("Exercise out of the money", "Shares received for options without a gain"),
    "L": ("Small purchase", "Bought for less than 10,000 dollars in six months"),
    "I": ("Plan", "Moved within a savings plan of the company"),
    "U": ("Takeover", "Given to the buyer of the company"),
    "W": ("Inheritance", "By will or inheritance"),
    "Z": ("Voting trust", "Moved into or out of a voting trust"),
    "E": ("Option written ended", "A written option ended"),
    "H": ("Option held ended", "An option held ended with a payment"),
    "K": ("Swap", "By a contract that follows the price of the share"),
}
_KINDS = ", ".join(f"('{code}', '{name}', '{what}')" for code, (name, what) in KINDS.items())
KIND_SQL = (
    f"SELECT code, kind, meaning, code IN ('P', 'S') AS at_the_market FROM (VALUES {_KINDS}) t(code, kind, meaning)"
)


def _date(column: str) -> str:
    return f"try_strptime(trim({column}), '%d-%b-%Y')::DATE"


def _yes(column: str) -> str:
    said = f"lower(trim({column}))"
    return f"CASE WHEN {said} IN ('1', 'true') THEN true WHEN {said} IN ('0', 'false') THEN false END"


# Some write the exchange before the symbol, as in "NASDAQ: AAPL". The braces are doubled for str.format.
_TICKER = r"^(?:[A-Z ]+:)?\s*([A-Z0-9]{{1,6}}(?:[.-][A-Z]{{1,2}})?)$"
# Of the people who sign one report together, a director or an officer comes before a fund that they lead.
TRADE_SQL = f"""
WITH reports AS (
  SELECT accession_number, {_date("filing_date")} AS filed_on, upper(trim(document_type)) LIKE '%/A' AS is_amendment,
    lpad(trim(issuercik), 10, '0') AS company_id, trim(issuername) AS company,
    nullif(regexp_extract(upper(trim(issuertradingsymbol)), '{_TICKER}', 1), '') AS ticker,
    {_yes("aff10b5one")} AS is_planned
  FROM {{reports}} QUALIFY row_number() OVER (PARTITION BY accession_number ORDER BY _ingested_at DESC) = 1
), people AS (
  SELECT accession_number, lpad(trim(rptownercik), 10, '0') AS insider_id, trim(rptownername) AS insider,
    CASE WHEN lower(rptowner_relationship) LIKE '%officer%' THEN 'Officer'
      WHEN lower(rptowner_relationship) LIKE '%director%' THEN 'Director'
      WHEN lower(rptowner_relationship) LIKE '%tenpercent%' THEN 'Large owner' ELSE 'Other' END AS role,
    nullif(trim(rptowner_title), '') AS title
  FROM {{owners}}
  QUALIFY row_number() OVER (PARTITION BY accession_number
    ORDER BY list_position(['Officer', 'Director', 'Large owner', 'Other'], role), insider_id) = 1
), typed AS (
  SELECT t.accession_number || '-' || t.nonderiv_trans_sk AS trade_id, t.accession_number AS accession, quarter,
    company_id, company, CASE WHEN ticker IN ('NONE', 'NA', 'NULL') THEN NULL ELSE ticker END AS ticker,
    insider_id, insider, role, title, {_date("trans_date")} AS trade_date, filed_on, is_amendment, is_planned,
    trim(security_title) AS security, upper(trim(trans_code)) AS code,
    CASE upper(trim(trans_acquired_disp_cd)) WHEN 'A' THEN 'In' WHEN 'D' THEN 'Out' END AS direction,
    try_cast(trans_shares AS DOUBLE) AS shares, try_cast(trans_pricepershare AS DOUBLE) AS price_usd,
    try_cast(shrs_ownd_folwng_trans AS DOUBLE) AS shares_after,
    upper(left(trim(direct_indirect_ownership), 1)) = 'D' AS is_direct, upper(trim(trans_timeliness)) = 'L' AS is_late,
    to_json(t) AS record, t._batch_id, t._ingested_at
  FROM {{trades}} t LEFT JOIN reports r USING (accession_number) LEFT JOIN people p USING (accession_number)
  QUALIFY row_number() OVER (PARTITION BY t.accession_number, t.nonderiv_trans_sk ORDER BY t._ingested_at DESC) = 1
)
SELECT *, CASE
  WHEN company_id IS NULL THEN 'no report'
  WHEN insider_id IS NULL THEN 'nobody named'
  WHEN trade_date IS NULL OR filed_on IS NULL THEN 'no date'
  WHEN trade_date > filed_on THEN 'a trade after its report'
  WHEN trade_date < DATE '1990-01-01' THEN 'a date long ago'
  WHEN code IS NULL OR code NOT IN ({", ".join(f"'{c}'" for c in KINDS)}) THEN 'no kind'
  WHEN direction IS NULL THEN 'neither in nor out'
  WHEN code || direction IN ('POut', 'SIn') THEN 'a purchase that gives shares away or a sale that brings some'
  WHEN coalesce(shares, 0) <= 0 THEN 'no shares'
  WHEN price_usd < 0 THEN 'a price below zero'
END AS reason
FROM typed
"""

# 1. A corrected report takes the place of the trades that it repeats: the same person, company, day, security and kind.
# 2. Some write the total in place of the price, and some foreign companies count shares of which many make one of the
#    receipts that the price is for. So a price is doubtful that is far from what others got for the same security,
#    or above 10,000 dollars (only one US share costs that much), or for 100 billion dollars together, and so are all
#    trades of a security of which somebody traded more than 200 million at more than a dollar. The value of these
#    trades is not known.
# 3. Funds that act together report one purchase several times: with the same number of shares left, it is one.
EXPENSIVE = "0001067983"  # Berkshire Hathaway, class A
FACT_SQL = """
WITH current AS (
  SELECT *, arg_max(accession, (filed_on, accession)) FILTER (WHERE is_amendment)
    OVER (PARTITION BY company_id, insider_id, trade_date, code, direction, lower(security)) AS newest
  FROM {trades}
), usual AS (
  SELECT company_id, lower(security) AS security, quarter(trade_date) AS q, year(trade_date) AS y,
    median(price_usd) AS price, count(*) AS n, bool_or(shares > 2e8 AND price_usd > 1) AS is_other_unit
  FROM {trades} WHERE code IN ('P', 'S') AND price_usd > 0 GROUP BY ALL
), judged AS (
  -- What is paid for shares from an option is far below the market, and right.
  SELECT c.*, coalesce(c.price_usd > 0 AND (u.is_other_unit OR c.shares * c.price_usd > 1e11
      OR (c.price_usd > 1e4 AND NOT (c.company_id = '{expensive}' AND c.price_usd < 2e6))
      OR (u.n >= 3 AND c.price_usd > 25 * u.price)
      OR (u.n >= 3 AND c.code IN ('P', 'S') AND c.price_usd < u.price / 25)), false) AS is_price_doubtful
  FROM current c LEFT JOIN usual u ON u.company_id = c.company_id AND u.security = lower(c.security)
    AND u.q = quarter(c.trade_date) AND u.y = year(c.trade_date)
  WHERE c.newest IS NULL OR c.newest = c.accession
), latest AS (
  SELECT company_id, arg_max(company, (filed_on, trade_id)) AS company,
    arg_max(ticker, (filed_on, trade_id)) FILTER (WHERE ticker IS NOT NULL) AS ticker
  FROM {trades} GROUP BY company_id
), named AS (
  SELECT insider_id, arg_max(insider, (filed_on, trade_id)) AS insider FROM {trades} GROUP BY insider_id
)
SELECT j.trade_id, j.trade_date, j.company_id, l.company, l.ticker, j.insider_id, n.insider, j.role, j.title, j.code,
  k.kind, j.direction, j.security, j.shares, j.price_usd,
  CASE WHEN NOT is_price_doubtful AND j.price_usd > 0 THEN j.shares * j.price_usd END AS value_usd,
  j.shares_after,
  CASE WHEN j.shares_after IS NOT NULL AND j.shares_after + j.shares > 0 THEN
    CASE j.direction WHEN 'Out' THEN -100 * j.shares / (j.shares_after + j.shares)
      ELSE CASE WHEN j.shares_after > j.shares THEN 100 * j.shares / (j.shares_after - j.shares) END END
  END AS change_pct,
  j.is_direct, j.is_planned, j.is_late, j.is_price_doubtful,
  j.code IN ('P', 'S') AND j.shares_after IS NOT NULL AND row_number() OVER (
    PARTITION BY j.company_id, j.trade_date, j.code, lower(j.security), j.shares, j.price_usd, j.shares_after
    ORDER BY j.insider_id, j.trade_id) > 1 AS is_repeat,
  j.filed_on, j.filed_on - j.trade_date AS days_to_report, j.accession
FROM judged j JOIN latest l USING (company_id) JOIN named n USING (insider_id) JOIN ({kinds}) k USING (code)
ORDER BY j.trade_date, j.trade_id
"""

INSIDER_SQL = """
SELECT insider_id, arg_max(insider, (filed_on, trade_id)) AS name, arg_max(role, (filed_on, trade_id)) AS role,
  arg_max(title, (filed_on, trade_id)) FILTER (WHERE title IS NOT NULL) AS title,
  arg_max(company, (filed_on, trade_id)) AS company, count(DISTINCT company_id) AS companies, count(*) AS trades,
  min(trade_date) AS first_trade, max(trade_date) AS last_trade
FROM fact GROUP BY insider_id ORDER BY insider_id
"""

COMPANY_SQL = """
SELECT company_id, any_value(company) AS name, any_value(ticker) AS ticker, count(DISTINCT insider_id) AS insiders,
  count(*) AS trades, max(trade_date) AS last_trade
FROM fact GROUP BY company_id ORDER BY company_id
"""

_MONTH = """last_day(trade_date) AS month_end,
  CASE WHEN role IN ('Officer', 'Director') THEN 'Directors and officers' ELSE 'Large owners' END AS who"""
# The first file also has the trades of some days before it: too few to call them a month.
_MARKET = """code IN ('P', 'S') AND NOT is_repeat
  AND trade_date >= (SELECT date_trunc('quarter', min(filed_on)) FROM fact)"""
_SUMS = """count(DISTINCT insider_id) FILTER (WHERE code = 'P') AS buyers,
  count(DISTINCT insider_id) FILTER (WHERE code = 'S') AS sellers,
  coalesce(sum(value_usd) FILTER (WHERE code = 'P'), 0) AS bought_usd,
  coalesce(sum(value_usd) FILTER (WHERE code = 'S'), 0) AS sold_usd,
  coalesce(sum(value_usd) FILTER (WHERE code = 'S' AND is_planned), 0) AS sold_by_plan_usd"""

COMPANY_MONTH_SQL = f"""
SELECT company_id, {_MONTH}, any_value(company) AS company, any_value(ticker) AS ticker, {_SUMS},
  bought_usd - sold_usd AS net_usd
FROM fact WHERE {_MARKET} GROUP BY ALL ORDER BY month_end, company_id, who
"""

MARKET_MONTH_SQL = f"""
SELECT {_MONTH}, count(DISTINCT company_id) FILTER (WHERE code = 'P') AS companies_bought,
  count(DISTINCT company_id) FILTER (WHERE code = 'S') AS companies_sold, {_SUMS},
  100.0 * buyers / nullif(buyers + sellers, 0) AS buyers_pct
FROM fact WHERE {_MARKET} GROUP BY ALL ORDER BY month_end, who
"""
