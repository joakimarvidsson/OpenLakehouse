"""SQL of the business pipeline. Industries are written as the Bureau prints them: 31-33 is a sector, 3121 a group in
it and 312120 an industry."""

from __future__ import annotations

_ORDER = (
    "AL01 AK02 AZ04 AR05 CA06 CO08 CT09 DE10 DC11 FL12 GA13 HI15 ID16 IL17 IN18 IA19 KS20 KY21 LA22 ME23 MD24 MA25 "
    "MI26 MN27 MS28 MO29 MT30 NE31 NV32 NH33 NJ34 NM35 NY36 NC37 ND38 OH39 OK40 OR41 PA42 RI44 SC45 SD46 TN47 TX48 "
    "UT49 VT50 VA51 WA53 WV54 WI55 WY56"
).split()
STATE_OF = {s[2:]: s[:2] for s in _ORDER}
USA = "US"
NOWHERE = "999"  # last digits of the "county" of businesses that work in the whole state
SEVERAL = {"31": "31-33", "44": "44-45", "48": "48-49"}  # sectors with more than one number

_WHOLE = "".join(f" WHEN '{n}' THEN '{name}'" for n, name in SEVERAL.items())
_SAME = " ".join(
    f"WHEN left({{0}}, 2) IN ({', '.join(repr(str(n)) for n in range(int(name[:2]), int(name[3:]) + 1))}) THEN '{name}'"
    for name in SEVERAL.values()
)


def sector(code: str) -> str:
    """The sector of any industry."""
    return f"CASE {_SAME.format(code)} ELSE left({code}, 2) END"


CODE = f"CASE rtrim(naics, '-/'){_WHOLE} ELSE rtrim(naics, '-/') END"
LEVEL = (
    "CASE length(rtrim(naics, '-/')) WHEN 0 THEN 'total' WHEN 2 THEN 'sector' WHEN 4 THEN 'group' ELSE 'industry' END"
)

# D and S: the Bureau keeps the number secret and writes 0.
_NUMBER = "CASE WHEN {0}_nf IN ('D', 'S') THEN NULL ELSE CAST({0} AS BIGINT) END"
SILVER_SQL = f"""
SELECT area, CAST(year AS INTEGER) AS year, place, {LEVEL} AS level, nullif({CODE}, '') AS industry_code,
    CASE WHEN rtrim(naics, '-/') <> '' THEN {sector("naics")} END AS sector_code,
    CAST(est AS INTEGER) AS establishments, {_NUMBER.format("emp")} AS employees,
    {_NUMBER.format("ap")} * 1000 AS payroll_usd
FROM raw ORDER BY area, place, industry_code NULLS FIRST
"""  # noqa: S608

# The newest name of each
NAMES_SQL = f"""
SELECT DISTINCT ON (industry_code) {CODE} AS industry_code, name AS industry, {LEVEL} AS level,
    {sector("naics")} AS sector_code,
    CASE WHEN length(rtrim(naics, '-/')) >= 4 THEN left(naics, 4) END AS group_code
FROM (SELECT code AS naics, name, since FROM names WHERE kind = 'industry')
WHERE length(rtrim(naics, '-/')) IN (2, 4, 6) ORDER BY industry_code, since DESC
"""  # noqa: S608
INDUSTRY_SQL = """
SELECT n.industry_code, n.industry, n.level, n.sector_code, s.industry AS sector, n.group_code,
    g.industry AS industry_group
FROM named n JOIN named s ON s.industry_code = n.sector_code LEFT JOIN named g ON g.industry_code = n.group_code
ORDER BY 1
"""

# Names as in the other tables of counties: without the words County, Parish and Planning Region
COUNTY_SQL = r"""
SELECT DISTINCT ON (code) code AS county_code, st.state_code,
    regexp_replace(regexp_replace(name, ',[^,]*$', ''), ' (County|Parish|Planning Region)$', '')
        || ', ' || st.state AS county
FROM names JOIN states st ON st.fips = left(code, 2) WHERE kind = 'county' ORDER BY code, since DESC
"""

_PAY = "round({0}.payroll_usd / nullif({0}.employees, 0), 0)"
_FIGURES = f"m.establishments, m.employees, m.payroll_usd, {_PAY.format('m')} AS pay_per_employee_usd"
_SHARE = "round(100.0 * m.employees / nullif(t.employees, 0), 3)"
# Share of the jobs of the place, divided by the share of the jobs of the country
_TIMES = "round((m.employees / nullif(t.employees, 0)) / nullif(u.employees / nullif(ut.employees, 0), 0), 2)"
_TOTALS = """JOIN {usa} ut ON ut.level = 'total' AND ut.year = m.year
LEFT JOIN {usa} u ON u.level = m.level AND u.industry_code = m.industry_code AND u.year = m.year"""


def by_industry(area: str, level: str) -> str:
    """The rows of one level with names and shares. ``places``, ``named``, ``patterns`` and ``usa`` are tables."""
    place = {
        "county": "p.county_code, m.year, m.industry_code, p.county, p.state_code",
        "state": "p.state_code, m.year",
    }
    name = {
        "sector": "n.industry AS sector",
        "group": "n.industry, n.sector_code, n.sector",
        "industry": "n.industry, n.group_code, n.industry_group, n.sector_code, n.sector",
    }[level]
    keys = place[area] if area == "county" else f"{place[area]}, m.industry_code"
    keys = keys.replace("m.industry_code", "m.industry_code AS sector_code") if level == "sector" else keys
    return f"""
SELECT {keys}, {name}, {_FIGURES}, {_SHARE} AS jobs_pct, {_TIMES} AS times_usa_share
FROM patterns m JOIN places p ON p.place = m.place JOIN industries n USING (industry_code)
JOIN patterns t ON t.area = m.area AND t.place = m.place AND t.year = m.year AND t.level = 'total'
{_TOTALS.format(usa="usa")}
WHERE m.area = '{area}' AND m.level = '{level}' ORDER BY 1, 3"""  # noqa: S608


# The country by sector, group and industry. The file has no groups, so they are added up.
USA_SQL = """
SELECT year, level, industry_code, establishments, employees, payroll_usd FROM patterns WHERE area = 'usa'
UNION ALL
SELECT year, 'group', left(industry_code, 4), sum(establishments), sum(employees), sum(payroll_usd)
FROM patterns WHERE area = 'usa' AND level = 'industry' GROUP BY ALL
"""


def usa(level: str) -> str:
    keys = {
        "sector": "m.year, m.industry_code AS sector_code, n.industry AS sector",
        "industry": "m.year, m.industry_code, n.industry, n.group_code, n.industry_group, n.sector_code, n.sector",
    }[level]
    return f"""
SELECT {keys}, {_FIGURES}, {_SHARE} AS jobs_pct
FROM usa m JOIN industries n USING (industry_code) JOIN usa t ON t.level = 'total' AND t.year = m.year
WHERE m.level = '{level}' ORDER BY 1, 2"""  # noqa: S608


def totals(area: str) -> str:
    """All industries together, and the sector with the most jobs."""
    keys = {"county": "p.county_code, m.year, p.county, p.state_code", "state": "p.state_code, m.year"}[area]
    return f"""
SELECT {keys}, {_FIGURES}, s.sector AS largest_sector,
    round(100.0 * s.employees / nullif(m.employees, 0), 1) AS largest_sector_pct
FROM patterns m JOIN places p ON p.place = m.place
LEFT JOIN (SELECT place, arg_max(industry, employees) AS sector, max(employees) AS employees
    FROM patterns JOIN industries USING (industry_code) WHERE area = '{area}' AND patterns.level = 'sector' GROUP BY 1
) s ON s.place = m.place
WHERE m.area = '{area}' AND m.level = 'total' ORDER BY 1"""  # noqa: S608


USA_YEAR_SQL = f"""
WITH m AS (SELECT * FROM patterns WHERE area = 'usa' AND level = 'total')
SELECT m.year, {_FIGURES}, round(100.0 * m.employees / lag(m.employees) OVER (ORDER BY m.year) - 100, 1)
    AS employees_change_pct
FROM m ORDER BY 1"""  # noqa: S608

# Against the year before, where that is there
CHANGE_SQL = """
SELECT m.*, round(100.0 * m.employees / nullif(b.employees, 0) - 100, 1) AS employees_change_pct
FROM {table} m LEFT JOIN {table} b ON b.{key} = m.{key} AND b.year = m.year - 1 ORDER BY m.year, m.{key}
"""
FIT_SQL = """
SELECT year, sum(establishments) FILTER (area = 'county')::BIGINT AS counties,
    sum(establishments) FILTER (area = 'state')::BIGINT AS states,
    sum(establishments) FILTER (area = 'usa')::BIGINT AS usa,
    sum(employees) FILTER (area = 'state')::BIGINT AS state_jobs,
    sum(employees) FILTER (area = 'usa')::BIGINT AS usa_jobs
FROM {table} WHERE level = 'total' GROUP BY 1 ORDER BY 1
"""
