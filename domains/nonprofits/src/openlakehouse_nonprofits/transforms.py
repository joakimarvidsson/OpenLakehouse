"""SQL of the pipeline of nonprofits."""

from __future__ import annotations

# Section 501(c) of the tax law, by its number. The names are short for those of the guide of the IRS.
KINDS = {
    "02": "Title-holding corporation",
    "03": "Charity, church, school or foundation",
    "04": "Civic league or social welfare",
    "05": "Labor union or farm organization",
    "06": "Business league or chamber of commerce",
    "07": "Social or sports club",
    "08": "Fraternal society with insurance",
    "09": "Employees' benefit association",
    "10": "Fraternal society",
    "12": "Mutual insurance or utility cooperative",
    "13": "Cemetery",
    "14": "Credit union",
    "15": "Small mutual insurer",
    "17": "Unemployment benefit trust",
    "19": "Veterans' organization",
    "25": "Title-holding corporation",
    "92": "Private foundation as a trust",
}
OTHER_KIND = "Other"
_KIND = " ".join(f"WHEN '{code}' THEN '{name.replace(chr(39), chr(39) * 2)}'" for code, name in KINDS.items())
_TYPE = """CASE WHEN subsection = '92' OR foundation IN ('02', '03', '04') THEN 'private foundation'
        WHEN subsection <> '03' THEN 'no charity' WHEN foundation = '10' THEN 'church'
        WHEN foundation = '11' THEN 'school' WHEN foundation = '12' THEN 'hospital or medical research'
        WHEN foundation IN ('17', '21', '22', '23', '24') THEN 'supports another charity'
        ELSE 'public charity' END"""

SILVER_SQL = f"""
SELECT ein, trim(regexp_replace(name, '\\s+', ' ', 'g')) AS name, nullif(trim(sort_name), '') AS second_name,
    trim(city) AS city, nullif(trim(state), '') AS state, left(zip, 5) AS zip_code, subsection,
    CASE subsection {_KIND} ELSE '{OTHER_KIND}' END AS kind, {_TYPE} AS charity_type,
    deductibility = '1' AS gifts_are_deductible, nullif("group", '0000') AS group_number,
    CASE WHEN regexp_full_match(ruling, '(19|20)\\d{{4}}') THEN CAST(left(ruling, 4) AS INTEGER) END
        AS recognized_year,
    CASE WHEN regexp_full_match(tax_period, '20\\d\\d(0[1-9]|1[0-2])')
        THEN last_day(strptime(tax_period, '%Y%m')::DATE) END AS tax_year_end,
    CAST(nullif(revenue_amt, '') AS BIGINT) AS revenue_usd, CAST(nullif(income_amt, '') AS BIGINT) AS receipts_usd,
    CAST(nullif(asset_amt, '') AS BIGINT) AS assets_usd,
    coalesce(a.activity_code, f.activity_code, 'Z') AS activity_code
FROM raw
LEFT JOIN activities a ON a.activity_code = upper(left(ntee_cd, 3))
LEFT JOIN activities f ON f.activity_code = upper(left(ntee_cd, 1))
ORDER BY ein
"""

ORGANIZATIONS_SQL = """
SELECT o.ein, o.name, o.second_name, o.city, s.state_code, o.zip_code, a.field_code, a.field, o.activity_code,
    a.activity, o.kind, o.charity_type, o.gifts_are_deductible, o.group_number IS NOT NULL AS is_in_a_group,
    o.recognized_year, o.tax_year_end, o.revenue_usd, o.receipts_usd, o.assets_usd
FROM organizations o JOIN activities a USING (activity_code) LEFT JOIN states s ON s.state_code = o.state
ORDER BY o.ein
"""
_FIGURES = """count(*) AS organizations, count(*) FILTER (kind = '{charity}') AS charities,
    count(*) FILTER (revenue_usd > 0) AS with_revenue, sum(revenue_usd)::BIGINT AS revenue_usd,
    sum(assets_usd)::BIGINT AS assets_usd, arg_max(name, revenue_usd) AS largest,
    max(revenue_usd) AS largest_revenue_usd""".format(charity=KINDS["03"])
STATE_FIELD_SQL = f"""
SELECT state_code, field_code, field, {_FIGURES} FROM gold WHERE state_code IS NOT NULL GROUP BY ALL ORDER BY 1, 2
"""  # noqa: S608
FIELD_YEAR_SQL = """
SELECT recognized_year AS year, field_code, field, count(*) AS organizations
FROM gold WHERE recognized_year >= 1950 GROUP BY ALL ORDER BY 1, 2
"""
