"""SQL of the pipeline of how Americans live."""

from __future__ import annotations

from typing import NamedTuple

# A number below zero stands for one that is not known, such as -666666666, and a margin of -555555555 for none.
SILVER_SQL = """
SELECT area, place, year, years, any_value(name) AS name, part,
    if(min(estimate::DOUBLE) >= 0 AND count(nullif(estimate, '')) = count(*), sum(estimate::DOUBLE), NULL) AS estimate,
    if(count(*) = 1 AND min(margin::DOUBLE) >= 0, min(margin::DOUBLE), NULL) AS margin
FROM (SELECT * REPLACE (nullif(estimate, '') AS estimate, nullif(margin, '') AS margin) FROM raw)
WHERE NOT (area = 'state' AND place = '72') AND NOT (area IN ('county', 'city') AND place LIKE '72%')
    AND NOT (area = 'metro' AND name LIKE '%, PR M%')
GROUP BY area, place, year, years, part ORDER BY years, year, area, place, part
"""

# People in the states, and in an edition with all counties also in these, are the people of the country.
FIT_SQL = """
SELECT year, years, sum(estimate) FILTER (area = 'usa') AS usa, sum(estimate) FILTER (area = 'state') AS states,
    sum(estimate) FILTER (area = 'county' AND years = 5) AS counties, count(*) FILTER (area = 'county') AS n
FROM estimates WHERE part = 'population' GROUP BY 1, 2 ORDER BY 1, 2
"""
# Parts that are larger than their whole: a sign that a column has moved.
WHOLE = {
    "poor": "poverty_known",
    "unemployed": "civilian_labor_force",
    "in_labor_force": "adults",
    "tenants_30_pct": "tenants",
    "renting": "households",
    "empty_homes": "homes",
    "lives_alone": "households",
    "degree": "aged_25",
    "diploma": "aged_25",
    "drove_alone": "workers",
    "public_transport": "workers",
    "from_home": "workers",
    "uninsured": "insurance_known",
    "born_abroad": "birthplace_known",
    "only_english": "aged_5",
    "no_internet": "internet_known",
    "no_car": "cars_known",
    "veterans": "aged_18",
}
TOO_LARGE_SQL = f"""
WITH pairs AS (SELECT * FROM (VALUES {", ".join(f"('{a}', '{b}')" for a, b in WHOLE.items())}) t (part, whole))
SELECT DISTINCT p.part || ' in ' || p.year FROM estimates p JOIN pairs USING (part)
JOIN estimates w ON w.part = pairs.whole AND w.area = p.area AND w.place = p.place AND w.year = p.year
    AND w.years = p.years
WHERE p.estimate > w.estimate
"""  # noqa: S608


class Figure(NamedTuple):
    name: str
    kind: str  # count, usd, pct or number
    sql: str  # "part" stands for the estimate of a part
    doc: str


def _pct(part: str, whole: str) -> str:
    return f"round(100 * {part} / nullif({whole}, 0), 1)"


FIGURES = (
    Figure("population", "count", "population", "People who live there"),
    Figure("median_age", "number", "median_age", "Half of the people are older, half are younger"),
    Figure(
        "household_income_usd",
        "usd",
        "income",
        "Median income of a household in a year before taxes, US dollars. 250001 stands for more than 250,000",
    ),
    Figure("household_income_margin_usd", "usd", "m_income", "Margin of error of it, plus or minus, 90% sure"),
    Figure("income_inequality_gini", "number", "gini", "0: all households earn the same. 1: one has everything"),
    Figure("poor_pct", "pct", _pct("poor", "poverty_known"), "People below the poverty line, %"),
    Figure(
        "unemployed_pct",
        "pct",
        _pct("unemployed", "civilian_labor_force"),
        "Out of work and looking for some, % of the labor force. From a survey over the whole year, so not the same as "
        "the official monthly rate",
    ),
    Figure("unemployed", "count", "unemployed", "People who are out of work and look for some"),
    Figure("in_labor_force_pct", "pct", _pct("in_labor_force", "adults"), "Work or look for work, % of those over 15"),
    Figure(
        "rent_usd",
        "usd",
        "rent",
        "Median rent that tenants pay in a month, with water and energy, US dollars. 3501 stands for more than 3,500",
    ),
    Figure("rent_margin_usd", "usd", "m_rent", "Margin of error of it, plus or minus, 90% sure"),
    Figure("rent_of_income_pct", "pct", "rent_share", "Rent of the median tenant, % of the income of the household"),
    Figure(
        "rent_over_30_pct",
        "pct",
        _pct("tenants_30_pct", "tenants - tenants_unknown"),
        "Tenants who pay 30% of their income or more for rent, % of tenants",
    ),
    Figure(
        "rent_over_50_pct",
        "pct",
        _pct("tenants_50_pct", "tenants - tenants_unknown"),
        "Tenants who pay half of their income or more for rent, % of tenants",
    ),
    Figure("renting_pct", "pct", _pct("renting", "households"), "Households that rent their home, %. Others own it"),
    Figure(
        "home_value_usd",
        "usd",
        "home_value",
        "Median value of a home that its owner lives in, as the owner sees it, US dollars. 2000001, or since 2025 "
        "3000001, stands for more",
    ),
    Figure("home_value_margin_usd", "usd", "m_home_value", "Margin of error of it, plus or minus, 90% sure"),
    Figure("empty_homes_pct", "pct", _pct("empty_homes", "homes"), "Homes where nobody lives, holiday homes too, %"),
    Figure("people_per_home", "number", "people_per_home", "People in a household on average"),
    Figure("lives_alone_pct", "pct", _pct("lives_alone", "households"), "Households of one person, %"),
    Figure("degree_pct", "pct", _pct("degree", "aged_25"), "Have a bachelor's degree or more, % of those over 24"),
    Figure(
        "no_diploma_pct",
        "pct",
        _pct("(aged_25 - degree - diploma)", "aged_25"),
        "Did not finish high school, % of those over 24",
    ),
    Figure(
        "commute_minutes",
        "number",
        "round(travel_minutes / nullif(workers - from_home, 0), 1)",
        "Way to work on average, minutes for one way, without those who work from home",
    ),
    Figure("drive_alone_pct", "pct", _pct("drove_alone", "workers"), "Drive to work alone, % of workers"),
    Figure("public_transport_pct", "pct", _pct("public_transport", "workers"), "Bus, train or ferry to work, %"),
    Figure("walk_pct", "pct", _pct("walked", "workers"), "Walk to work, % of workers"),
    Figure("work_from_home_pct", "pct", _pct("from_home", "workers"), "Work from home, % of workers"),
    Figure("no_health_insurance_pct", "pct", _pct("uninsured", "insurance_known"), "Without health insurance, %"),
    Figure(
        "born_abroad_pct",
        "pct",
        _pct("born_abroad", "birthplace_known"),
        "Immigrants: born in another country and no US citizen by birth, % of people",
    ),
    Figure(
        "other_language_pct",
        "pct",
        _pct("(aged_5 - only_english)", "aged_5"),
        "Speak another language than English at home, % of those over 4",
    ),
    Figure("no_internet_pct", "pct", _pct("no_internet", "internet_known"), "Households without internet, %"),
    Figure("no_car_pct", "pct", _pct("no_car", "cars_known"), "Households without a car, %"),
    Figure("veterans_pct", "pct", _pct("veterans", "aged_18"), "Served in the armed forces, % of adults"),
)
MARGINS = ("income", "rent", "home_value")
CHANGES = {"rent_change_pct": "rent", "household_income_change_pct": "income"}


def wide_sql(parts: tuple[str, ...]) -> str:
    """One row for each area and edition, with a column for each part."""
    columns = [f"max(estimate) FILTER (part = '{p}') AS {p}" for p in parts]
    columns += [f"max(margin) FILTER (part = '{p}') AS m_{p}" for p in MARGINS]
    return f"SELECT area, place, year, years, any_value(name) AS name, {', '.join(columns)} FROM estimates GROUP BY ALL"  # noqa: S608


# Counties are written as in the other tables of counties, and cities without what kind of place they are.
_COUNTY = r"regexp_replace(w.name, '\s+(County|Parish|Planning Region),', ',')"
_CITY = (
    r"regexp_replace(regexp_replace(w.name, '\s*\(balance\),', ','), "
    r"'\s+(city|CDP|town|village|municipality|urban county|"
    r"(unified|consolidated|metro|metropolitan) government),', ',')"
)
KEYS = {
    "usa": "",
    "state": "s.state_code, ",
    "county": "w.place AS county_code, ",
    "city": "w.place AS city_code, ",
    "metro": "w.place AS metro_code, ",
}
NAMES = {
    "usa": "",
    "state": "s.state, ",
    "county": f"if(w.place = '11001', 'District of Columbia', {_COUNTY}) AS county, s.state_code, ",
    "city": f"{_CITY} AS city, s.state_code, ",
    "metro": r"regexp_replace(w.name, '\s+M\w+ Area$', '') AS metro, w.name LIKE '% Metro Area' AS is_metro, ",
}


def gold_sql(area: str) -> str:
    figures = ", ".join(f"{f.sql} AS {f.name}" for f in FIGURES)
    # Editions of five years overlap, so they are not compared.
    changes = (
        ""
        if area == "county"
        else "".join(
            f", round(100 * {p} / first({p}) OVER same - 100, 1) AS {name}, "
            f"abs({p} - first({p}) OVER same) > sqrt(m_{p} ** 2 + first(m_{p}) OVER same ** 2) AS {name[:-4]}_is_clear"
            for name, p in CHANGES.items()
        )
    )
    window = (
        ""
        if area == "county"
        else "WINDOW same AS (PARTITION BY w.place ORDER BY year RANGE BETWEEN 1 PRECEDING AND 1 PRECEDING)"
    )
    return f"""
SELECT {KEYS[area]}year, {NAMES[area]}{figures}{changes}
FROM wide w LEFT JOIN states s ON s.state = regexp_replace(w.name, '^.*, ', '')
WHERE area = '{area}' AND years = {5 if area == "county" else 1} {window} ORDER BY ALL"""  # noqa: S608
