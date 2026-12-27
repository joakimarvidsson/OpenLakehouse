"""SQL of the pipeline of new homes."""

from __future__ import annotations

REST = ("000", "999")  # last digits of the "county" of offices that belong to no county


def _sum(what: str, sizes: tuple[str, ...], prefix: str = "") -> str:
    return " + ".join(f"CAST(nullif({prefix}{what}_{size}, '') AS BIGINT)" for size in sizes)


_ALL = ("1", "2", "3_4", "5")
# The number of each state comes from the files of the states.
NUMBERS_SQL = """
SELECT DISTINCT p.{column} AS state_number, s.state_code, s.name AS state
FROM {table} p JOIN states s ON s.state = upper(p.name) WHERE p.area = 'state'
"""
# The values of states are in thousands. Until 2015 a few counties are there twice, under an old and a new name.
SILVER_SQL = f"""
SELECT DISTINCT ON (area, place, year, so_far) CASE
        WHEN r.area = 'county' AND r.state NOT IN (SELECT state_number FROM numbers) THEN 'territory'
        WHEN r.area = 'county' AND (r.county IN {REST} OR r.name LIKE '%Balance of State%')
        THEN 'rest of a state' WHEN r.area = 'county' THEN 'county'
        WHEN r.state = 'US' THEN 'usa' WHEN r.state LIKE 'R%' THEN 'region' WHEN r.state LIKE 'D%' THEN 'division'
        WHEN s.state_code IS NULL THEN 'territory' ELSE 'state' END AS area,
    r.state || coalesce(r.county, '') AS place, r.year, r.so_far, r.name,
    CASE WHEN regexp_full_match(r.state, '\\d\\d') THEN r.state END AS state_number,
    {_sum("buildings", _ALL)} AS buildings, {_sum("homes", _ALL)} AS homes, {_sum("homes", ("1",))} AS single_homes,
    {_sum("homes", ("2", "3_4"))} AS homes_2_to_4, {_sum("homes", ("5",))} AS apartments,
    ({_sum("value", _ALL)}) * if(r.area = 'state', 1000, 1) AS value_usd, {_sum("homes", _ALL, "told_")} AS homes_told
FROM raw r LEFT JOIN states s ON s.state = upper(r.name) ORDER BY area, place, year, so_far, name DESC
"""  # noqa: S608

# Counties that are there twice with other figures
TWICE_SQL = """
SELECT DISTINCT state || county || ' in ' || year FROM raw WHERE area = 'county' AND county NOT IN ('000', '999')
GROUP BY state, county, year, so_far HAVING count(DISTINCT homes_1 || ' ' || homes_5 || ' ' || value_1) > 1
"""
FIT_SQL = """
SELECT year, so_far, sum(homes) FILTER (area IN ('county', 'rest of a state'))::BIGINT AS counties,
    sum(homes) FILTER (area = 'state')::BIGINT AS states, sum(homes) FILTER (area = 'usa')::BIGINT AS usa
FROM permits GROUP BY ALL ORDER BY ALL
"""

# A county has its newest name, written as in the other tables of counties: without the words County and Parish, and
# the cities that belong to no county with a small "city".
NAMES = {
    "11001": "District of Columbia",
    "17099": "LaSalle",
    "24033": "Prince George''s",
    "24035": "Queen Anne''s",
    "24037": "St. Mary''s",
    "27073": "Lac qui Parle",
    "35013": "Doña Ana",
}
_NAMES = " ".join(f"WHEN '{place}' THEN '{name}'" for place, name in NAMES.items())
PLACES_SQL = rf"""
WITH newest AS (
    SELECT DISTINCT ON (place) area, place, state_number,
        regexp_replace(regexp_replace(name, '@\d+$', ''), '\s*\(Independent C.*$', '') AS name
    FROM permits ORDER BY place, year DESC, so_far DESC
)
SELECT p.place, n.state_code, CASE WHEN p.area = 'county' THEN CASE p.place {_NAMES} ELSE
    CASE WHEN regexp_matches(p.place, '^(24|29|51)[5-8]') THEN regexp_replace(p.name, '\s*City$', '') || ' city'
    ELSE regexp_replace(p.name, '\s+(County|Parish|Planning Region)$', '') END END || ', ' || n.state END AS county
FROM newest p LEFT JOIN numbers n USING (state_number)
"""  # noqa: S608

FIGURES = """m.homes, m.single_homes, m.homes_2_to_4, m.apartments,
    round(100.0 * m.apartments / nullif(m.homes, 0), 1) AS apartments_pct, m.buildings, m.value_usd,
    round(m.value_usd / nullif(m.homes, 0), 0) AS value_per_home_usd,
    CASE WHEN m.homes_told <= m.homes THEN round(100.0 * (m.homes - m.homes_told) / nullif(m.homes, 0), 1) END
        AS estimated_pct"""
_KEYS = {"county": "p.place AS county_code, {0}, p.county, p.state_code", "state": "p.state_code, {0}", "usa": "{0}"}


def by_year(area: str) -> str:
    """Each year, against the year before where that is there."""
    return f"""
SELECT {_KEYS[area].format("m.year")}, {FIGURES},
    round(100.0 * m.homes / nullif(b.homes, 0) - 100, 1) AS homes_change_pct
FROM permits m JOIN places p USING (place)
LEFT JOIN permits b ON b.area = m.area AND b.place = m.place AND b.year = m.year - 1 AND b.so_far = 0
WHERE m.area = '{area}' AND m.so_far = 0 ORDER BY 1, 2"""  # noqa: S608


def so_far(area: str) -> str:
    """The months of the newest year, against the same months of the year before."""
    return f"""
SELECT {_KEYS[area].format("last_day(make_date(m.year, m.so_far, 1)) AS month_end")}, {FIGURES},
    b.homes AS homes_year_before, round(100.0 * m.homes / nullif(b.homes, 0) - 100, 1) AS homes_change_pct
FROM permits m JOIN places p USING (place)
LEFT JOIN permits b ON b.area = m.area AND b.place = m.place AND b.year = m.year - 1 AND b.so_far = m.so_far
WHERE m.area = '{area}' AND m.so_far > 0 AND m.year = (SELECT max(year) FROM permits WHERE so_far > 0)
ORDER BY 1"""  # noqa: S608
