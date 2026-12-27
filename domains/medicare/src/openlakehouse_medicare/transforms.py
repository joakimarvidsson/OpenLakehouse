"""The SQL of the Medicare pipeline. ``{drugs}`` and the like are table names."""

from __future__ import annotations

from .source import PART_B, PART_D, RECENT, SERVICES

_NUMBER = "try_cast(nullif(nullif(trim({c}), '*'), 'NA') AS DOUBLE)"  # '*': too few people to say


def _n(column: str) -> str:
    return _NUMBER.format(c=column)


# A star behind a name: the row has several products or forms, such as tablets and drops. The same drug can be
# written in two ways.
DRUG_SILVER_SQL = f"""
WITH typed AS (
    SELECT dataset, edition, period AS raw_period, spending AS raw_spending, drug AS raw_drug,
           trim(rtrim(trim(drug), '*')) AS drug, nullif(trim(rtrim(trim(generic_name), '*')), '') AS generic_name,
           drug LIKE '%*' AS is_mixed,
           nullif(maker, 'Overall') IS NULL AS is_total, nullif(trim(maker), 'Overall') AS maker,
           try_cast(left(period, 4) AS INTEGER) AS year,
           coalesce(try_cast(regexp_extract(period, 'Q(\\d)\\)', 1) AS INTEGER), 4) AS through_quarter,
           {_n("spending")} AS spending_usd, {_n("units")} AS units, {_n("claims")}::BIGINT AS claims,
           {_n("people")}::BIGINT AS people, {_n("unit_price")} AS unit_price_usd,
           CASE trim(doubtful) WHEN '1' THEN true WHEN '0' THEN false END AS is_price_doubtful,
           _batch_id, _ingested_at
    FROM batch
), checked AS (
    SELECT *, CASE
        WHEN coalesce(drug, '') = '' THEN 'no name'
        WHEN year IS NULL OR year NOT BETWEEN 2006 AND 2100 OR through_quarter NOT BETWEEN 1 AND 4
            THEN 'period cannot be read'
        WHEN spending_usd IS NULL THEN 'spending cannot be read'
        WHEN spending_usd < 0 OR units < 0 OR claims < 0 OR people < 0 THEN 'below zero'
        END AS reason
    FROM typed WHERE raw_spending IS NOT NULL  -- the drug was not sold in that year
)
SELECT CASE dataset WHEN '{RECENT}' THEN '{PART_D}' ELSE dataset END AS program, dataset = '{RECENT}' AS is_recent,
       lower(drug) || coalesce(' | ' || lower(generic_name), '') AS drug_id, * EXCLUDE (dataset)
FROM checked
"""

_SERVICE_COLUMNS = ", ".join(
    f"{_n(pay.lower())} AS pay_{i}, {_n(std.lower())} AS std_{i}, "
    f"{_n(people.lower()) + '::BIGINT' if people else 'NULL::BIGINT'} AS people_{i}"
    for i, (pay, std, people) in enumerate(SERVICES.values())
)
REGION_SILVER_SQL = f"""
WITH typed AS (
    SELECT year AS raw_year, bene_geo_desc AS raw_place, try_cast(year AS INTEGER) AS year,
           lower(bene_geo_lvl) AS level, trim(bene_age_lvl) AS age_group,
           CASE WHEN bene_geo_lvl = 'National' THEN 'US' ELSE left(bene_geo_desc, 2) END AS state_code,
           CASE WHEN bene_geo_lvl = 'County' THEN bene_geo_cd END AS county_code,
           CASE WHEN bene_geo_lvl = 'County' THEN substr(bene_geo_desc, 4) END AS county,
           {_n("benes_total_cnt")}::BIGINT AS people, {_n("benes_om_cnt")}::BIGINT AS people_original,
           {_n("benes_ma_cnt")}::BIGINT AS people_private_plan, {_n("bene_avg_age")} AS average_age,
           100 * {_n("bene_feml_pct")} AS women_pct, 100 * {_n("bene_dual_pct")} AS with_medicaid_pct,
           {_n("tot_mdcr_pymt_amt")} AS payments_usd, {_n("tot_mdcr_stdzd_pymt_amt")} AS payments_same_price_usd,
           {_n("ip_cvrd_stays_per_1000_benes")} AS hospital_stays_per_1000,
           100 * {_n("acute_hosp_readmsn_pct")} AS readmitted_pct,
           {_n("er_visits_per_1000_benes")} AS emergency_visits_per_1000,
           {_SERVICE_COLUMNS}, _batch_id, _ingested_at
    FROM batch
)
SELECT *, CASE
    WHEN year IS NULL OR year NOT BETWEEN 2007 AND 2100 THEN 'year cannot be read'
    WHEN level NOT IN ('national', 'state', 'county') OR level IS NULL THEN 'unknown level'
    WHEN state_code IS NULL OR state_code NOT SIMILAR TO '[A-Z]{{2}}' OR raw_place = 'Territory'
        THEN 'no single state'
    WHEN level = 'county' AND (county_code IS NULL OR county_code NOT SIMILAR TO '[0-9]{{5}}') THEN 'no county code'
    WHEN level = 'county' AND county_code LIKE '%000' THEN 'county unknown'
    WHEN state_code = 'ZZ' THEN 'no single state'
    WHEN payments_usd < 0 OR people < 0 THEN 'below zero'
    END AS reason
FROM typed
"""
# One row for each place, year, age group and kind of care.
SERVICE_SILVER_SQL = " UNION ALL ".join(
    f"SELECT level, state_code, county_code, year, age_group, '{name}' AS service, pay_{i} AS payments_usd, "  # noqa: S608
    f"std_{i} AS payments_same_price_usd, people_{i} AS people_with_it, people_original, _batch_id, _ingested_at "
    "FROM sorted WHERE reason IS NULL"
    for i, name in enumerate(SERVICES)
)

DIM_DRUG_SQL = """
SELECT drug_id, arg_max(drug, (year, NOT is_recent)) AS drug, max(generic_name) AS generic_name,
       lower(any_value(drug)) <> lower(max(generic_name)) AS is_brand,
       string_agg(DISTINCT program, ', ' ORDER BY program) AS programs,
       min(year)::INTEGER AS first_year, max(year)::INTEGER AS last_year
FROM {drugs} GROUP BY 1 ORDER BY 1
"""
_PER = "spending_usd / nullif(claims, 0) AS per_claim_usd, spending_usd / nullif(people, 0) AS per_person_usd"
DRUG_YEAR_SQL = f"""
WITH prices AS (
    SELECT *, CASE WHEN lag(year) OVER w = year - 1 THEN lag(unit_price_usd) OVER w END AS price_before
    FROM {{drugs}} WHERE is_total AND NOT is_recent WINDOW w AS (PARTITION BY program, drug_id ORDER BY year)
)
SELECT program, drug_id, year, spending_usd, units, claims, people, {_PER}, unit_price_usd, is_mixed, is_price_doubtful,
       100 * (unit_price_usd / nullif(price_before, 0) - 1) AS unit_price_change_pct
FROM prices ORDER BY program, year, spending_usd DESC
"""
MAKER_YEAR_SQL = f"""
SELECT program, drug_id, maker, year, spending_usd, units, claims, people, {_PER}, unit_price_usd
FROM {{drugs}} WHERE NOT is_total AND NOT is_recent ORDER BY program, year, drug_id, maker
"""
RECENT_SQL = f"""
SELECT drug_id, year, through_quarter, through_quarter = 4 AS is_whole_year, spending_usd, claims, people, {_PER}
FROM {{drugs}} WHERE is_total AND is_recent ORDER BY year, spending_usd DESC
"""
PROGRAM_YEAR_SQL = """
SELECT f.program, f.year, count(*) AS drugs, sum(f.spending_usd) AS spending_usd, sum(f.claims)::BIGINT AS claims,
       sum(f.spending_usd) / nullif(sum(f.claims), 0) AS per_claim_usd,
       100 * coalesce(sum(f.spending_usd) FILTER (NOT d.is_brand), 0) / sum(f.spending_usd) AS generic_spending_pct,
       100 * coalesce(sum(f.claims) FILTER (NOT d.is_brand), 0) / nullif(sum(f.claims), 0) AS generic_claims_pct
FROM {drug_year} f JOIN {dim_drug} d USING (drug_id) GROUP BY 1, 2 ORDER BY 1, 2
"""
_REGION = """people, people_original, people_private_plan,
       100.0 * people_private_plan / nullif(people_private_plan + people_original, 0) AS private_plan_pct,
       average_age, women_pct, with_medicaid_pct,
       payments_usd, payments_usd / nullif(people_original, 0) AS per_person_usd,
       payments_same_price_usd / nullif(people_original, 0) AS per_person_same_price_usd,
       hospital_stays_per_1000, readmitted_pct, emergency_visits_per_1000"""
YEAR_SQL = f"""
SELECT year, age_group, {_REGION} FROM {{regions}} WHERE level = 'national' ORDER BY age_group, year
"""
STATE_YEAR_SQL = f"""
SELECT state_code, year, age_group, {_REGION} FROM {{regions}} WHERE level = 'state'
ORDER BY age_group, year, state_code
"""
COUNTY_YEAR_SQL = f"""
SELECT county_code, county, state_code, year, {_REGION}
FROM {{regions}} WHERE level = 'county' AND people IS NOT NULL ORDER BY year, county_code
"""
_SERVICE = """service, payments_usd, payments_usd / nullif(people_original, 0) AS per_person_usd,
       payments_same_price_usd / nullif(people_original, 0) AS per_person_same_price_usd, people_with_it,
       100.0 * people_with_it / nullif(people_original, 0) AS people_with_it_pct"""
SERVICE_YEAR_SQL = f"""
SELECT year, {_SERVICE} FROM {{services}}
WHERE level = 'national' AND age_group = 'All' ORDER BY year, payments_usd DESC
"""
STATE_SERVICE_YEAR_SQL = f"""
SELECT state_code, year, {_SERVICE} FROM {{services}}
WHERE level = 'state' AND age_group = 'All' AND payments_usd IS NOT NULL ORDER BY year, state_code, service
"""

# Each returns one row: the name of the check, whether it holds, what was found, what was expected.
DRUG_CHECK_SQL = f"""
WITH s AS (
    SELECT program, is_recent, year, sum(spending_usd) FILTER (is_total) AS whole,
           sum(spending_usd) FILTER (NOT is_total) AS parts
    FROM {{drugs}} WHERE program <> '{PART_B}' GROUP BY 1, 2, 3
)
SELECT 'makers add up to the drug' AS name, bool_and(coalesce(abs(parts / whole - 1), 1) < 0.005) AS ok,
       max(coalesce(abs(parts / whole - 1), 1)) AS found, 'at most 0.5% apart' AS wanted FROM s
"""
REGION_CHECK_SQL = """
WITH n AS (SELECT * FROM {regions} WHERE level = 'national' AND age_group = 'All'),
s AS (SELECT year, sum(payments_usd) AS total FROM {regions} WHERE level = 'state' AND age_group = 'All' GROUP BY 1),
c AS (
    SELECT year, sum(payments_usd) AS total FROM {services}
    WHERE level = 'national' AND age_group = 'All' GROUP BY 1
), gaps AS (
    SELECT coalesce(abs(s.total / n.payments_usd - 1), 1) AS states,
           coalesce(abs(c.total / n.payments_usd - 1), 1) AS care
    FROM n LEFT JOIN s USING (year) LEFT JOIN c USING (year)
)
SELECT 'states add up to the country' AS name, count(*) > 0 AND max(states) < 0.01 AS ok, max(states) AS found,
       'at most 1% apart' AS wanted FROM gaps
UNION ALL
SELECT 'kinds of care add up to the whole', count(*) > 0 AND max(care) < 0.005, max(care), 'at most 0.5% apart'
FROM gaps
"""
