"""The SQL of the space tables (ADR-0241). Dates of the catalogue are vague: "1957 Oct  4 1928:34", "1958 Jul 25",
"2026 Jan 15 2010?" or only "1962 May"."""

from __future__ import annotations

ORBITS = {
    "DSO": "deep space",
    "EEO": "away from Earth",
    "GEO": "geostationary",
    "GTO": "on the way to geostationary",
    "STO": "on the way to geostationary",
    "HEO": "very elliptical",
    "MOL": "very elliptical",
    "ISS": "space station",
    "LSS": "space station",
    "LEO": "low Earth",
    "SSO": "low Earth, over the poles",
    "MEO": "medium Earth",
    "MTO": "medium Earth",
}
KINDS = {"P": "satellite or spacecraft", "R": "rocket stage", "C": "part", "D": "debris"}


def _case(what: str, names: dict[str, str]) -> str:
    return f"CASE {what} " + " ".join(f"WHEN '{code}' THEN '{name}'" for code, name in names.items()) + " END"


def _tidy(column: str) -> str:
    return f"regexp_replace({column}, ' +', ' ', 'g')"


def _date(column: str) -> str:
    day = rf"regexp_extract({_tidy(column)}, '^\d{{4}} [A-Z][a-z]{{2}} \d{{1,2}}')"
    return f"try_strptime({day}, '%Y %b %-d')::DATE"


def _year(column: str) -> str:
    return rf"try_cast(regexp_extract({column}, '^\d{{4}}') AS INTEGER)"


def _time(column: str) -> str:
    """Seconds after midnight. Empty when only the day is known, or a time that the catalogue marks as unsure."""
    clock = r"'^\d{4} [A-Z][a-z]{2} \d{1,2} (\d\d)(\d\d)(?::(\d\d))?$', ['h', 'm', 's']"
    hours, minutes, seconds = (
        f"try_cast(regexp_extract({_tidy(column)}, {clock}).{part} AS INTEGER)" for part in ("h", "m", "s")
    )
    return f"3600 * {hours} + 60 * {minutes} + coalesce({seconds}, 0)"


def _first(column: str) -> str:
    """The first of several organizations, such as LERC in LERC/AFSSD, without the mark of a doubt."""
    return f"rtrim(split_part({column}, '/', 1), '?')"


def _rocket(column: str) -> str:
    """Chinese rockets are known by their English name."""
    return rf"regexp_replace(regexp_replace({column}, '^Chang Zheng', 'Long March'), '^CZ-?', 'Long March ')"


def _number(column: str) -> str:
    return f"try_cast({column} AS DOUBLE)"


# A customer after the slash stands for itself. Without one it follows from the kind of rocket.
_SERVICE = "split_part(\"group\", ' ', 1)"
_FOR = f"""CASE WHEN {_SERVICE} LIKE '%/%' THEN split_part({_SERVICE}, '/', 2)
    WHEN {_SERVICE} IN ('G', 'CG', 'CX') THEN 'G' WHEN {_SERVICE} IN ('CO', 'C') THEN 'C' END"""

# E: exploded on the pad before the launch. A: stopped on the pad. Z: no launch.
LAUNCH_SILVER = f"""
SELECT launch_tag AS launch_id, {_date("launch_date")} AS launch_date, {_year("launch_date")} AS year,
    {_date("launch_date")}::TIMESTAMP + to_seconds({_time("launch_date")}) AS launched_at,
    {_rocket("lv_type")} AS rocket, launch_site AS site_code_given, launch_pad AS launch_pad,
    {_first("agency")} AS operator_code, coalesce(flight, mission) AS mission,
    CASE WHEN substr(launchcode, 3) <> '' THEN try_cast(substr(launchcode, 3) AS INTEGER)
        WHEN launchcode[2] = 'S' THEN 100 WHEN launchcode[2] = 'U' THEN NULL ELSE 0 END AS success_pct,
    launchcode[2] AS result_code, launchcode[1] = 'D' AS is_deep_space,
    1000 * {_number("orbpay")} AS payload_kg,
    split_part(category, ' ', 2) AS orbit_code,
    CASE {_FOR} WHEN 'G' THEN 'government' WHEN 'OG' THEN 'government' WHEN 'C' THEN 'commercial'
        ELSE CASE WHEN {_FOR} LIKE '%C%' THEN 'government and commercial' WHEN {_FOR} LIKE '%G%' THEN 'government' END
        END AS customer,
    split_part("group", ' ', 2) = 'M' AS is_megaconstellation
FROM launches WHERE launchcode[2] NOT IN ('E', 'A', 'Z')"""

# The piece says which launch it came from: 2026-001A and 1957 ALP 2, but 2026-F01 for a launch that failed.
_LAUNCH_OF = r"""CASE WHEN piece[5] = '-' THEN regexp_extract(piece, '^\d{4}-[A-Z]?\d+')
    ELSE regexp_replace(piece, ' \d+$', '') END"""
OBJECT_SILVER = f"""
SELECT jcat AS object_id, try_cast(satcat AS INTEGER) AS norad_id, {_LAUNCH_OF} AS launch_id, name,
    {_case("type[1]", KINDS)} AS kind,
    {_first("owner")} AS owner_code, state AS state_code,
    {_date("ldate")} AS launch_date, {_year("ldate")} AS launch_year,
    {_date("sdate")} AS free_since, {_year("sdate")} AS free_since_year,
    {_date("ddate")} AS ended_on, {_year("ddate")} AS ended_year, expandedstatus AS status,
    expandedstatus LIKE 'In Earth orbit%' AND ddate IS NULL AS is_in_orbit,
    active = 'A' AS is_active,
    regexp_matches(coalesce(expandedstatus, ''),
        '^(Reentered Earth|Deorbited|Landed on Earth|Exploded|Crashed on Earth)') AND ddate IS NOT NULL AS was_in_orbit,
    {_number("perigee")} AS perigee_km, {_number("apogee")} AS apogee_km,
    {_number("inc")} AS inclination_deg, {_number("period")} AS period_min,
    CASE WHEN oporbit LIKE 'LLEO%' THEN 'low Earth, below 600 km'
        WHEN oporbit LIKE 'LEO%' THEN 'low Earth, 600 to 2,000 km'
        WHEN oporbit = 'MEO' THEN 'medium Earth' WHEN oporbit LIKE 'GEO%' THEN 'geostationary or near it'
        WHEN oporbit = 'GTO' OR oporbit LIKE 'HEO%' THEN 'very elliptical'
        WHEN oporbit IN ('VHEO', 'DSO', 'CLO', 'HCO', 'EEO', 'PCO') THEN 'far from Earth' END AS orbit
FROM objects WHERE type[1] <> 'Z'"""

COUNTRY_OF = """
SELECT o.code AS state_code, coalesce(c.country, max(coalesce(o.shortename, o.shortname)), 'Unknown') AS country,
    c.country_code FROM organizations o LEFT JOIN known_countries c ON c.code = o.code
GROUP BY o.code, c.country, c.country_code"""

SITE_CODES = """
SELECT s.site AS given, coalesce(k.stands_for, s.site) AS site_code
FROM sites s LEFT JOIN same_site k ON k.code = s.site"""

OPERATOR_SQL = """
WITH used AS (SELECT operator_code AS code FROM launch UNION SELECT owner_code FROM object)
SELECT u.code AS operator_code, coalesce(o.shortname, u.code) AS operator, coalesce(o.ename, o.name) AS full_name,
    CASE o.class WHEN 'A' THEN 'university or non-profit' WHEN 'B' THEN 'company' WHEN 'C' THEN 'civil government'
        WHEN 'D' THEN 'military' END AS kind,
    coalesce(c.country, 'Unknown') AS country, c.country_code
FROM used u LEFT JOIN organizations o USING (code) LEFT JOIN country_of c ON c.state_code = o.statecode
WHERE u.code IS NOT NULL"""

LAUNCH_SQL = f"""
WITH satellites AS (SELECT launch_id, count(*) AS n FROM object WHERE kind = '{KINDS["P"]}' GROUP BY 1)
SELECT l.launch_id, l.launch_date, l.year, l.launched_at, l.mission, l.rocket, r.rocket_family,
    s.site_code, s.launch_site, s.country AS site_country, l.launch_pad,
    l.operator_code, o.operator, o.country, o.country_code,
    CASE WHEN l.success_pct >= 75 THEN 'success' WHEN l.success_pct > 0 THEN 'partial failure'
        WHEN l.success_pct = 0 THEN 'failure'
        END AS result,
    l.success_pct >= 75 AS is_success, {_case("orbit_code", ORBITS)} AS orbit, is_deep_space, customer,
    is_megaconstellation, payload_kg, coalesce(n.n, 0) AS satellites
FROM launch l LEFT JOIN dim_rocket r USING (rocket) LEFT JOIN site_codes g ON g.given = l.site_code_given
LEFT JOIN dim_site s ON s.site_code = g.site_code LEFT JOIN dim_operator o ON o.operator_code = l.operator_code
LEFT JOIN satellites n USING (launch_id)"""

SITE_SQL = """
SELECT g.site_code, max(coalesce(k.name, s.shortename, s.shortname)) AS launch_site,
    max(coalesce(s.ename, s.name)) FILTER (s.site = g.site_code) AS full_name,
    max(CASE WHEN k.code IS NULL THEN c.country ELSE kc.country END) AS country,
    max(CASE WHEN k.code IS NULL THEN c.country_code ELSE kc.country_code END) AS country_code,
    max(try_cast(s.latitude AS DOUBLE)) FILTER (s.site = g.site_code) AS latitude,
    max(try_cast(s.longitude AS DOUBLE)) FILTER (s.site = g.site_code) AS longitude,
    sum(l.n)::BIGINT AS launches, min(l.first) AS first_launch, max(l.last) AS last_launch
FROM site_codes g JOIN sites s ON s.site = g.given LEFT JOIN known_as k ON k.code = g.site_code
LEFT JOIN country_of c ON c.state_code = s.statecode LEFT JOIN country_of kc ON kc.state_code = k.state
LEFT JOIN (SELECT site_code_given, count(*) AS n, min(launch_date) AS first, max(launch_date) AS last FROM launch
    GROUP BY 1) l ON l.site_code_given = s.site
GROUP BY 1 HAVING sum(l.n) > 0"""

ROCKET_SQL = f"""
WITH used AS (SELECT rocket, count(*) AS n, count(*) FILTER (success_pct >= 75) AS good, min(launch_date) AS first,
    max(launch_date) AS last FROM launch GROUP BY 1),
known AS (SELECT {_rocket("lv_name")} AS rocket,
    max({_rocket("replace(coalesce(genericname, lv_family), 'STS', 'Space Shuttle')")}) AS rocket_family,
    arg_min(lv_manufacturer, coalesce(lv_variant, '')) AS maker, max(try_cast(length AS DOUBLE)) AS length_m,
    max(try_cast(diameter AS DOUBLE)) AS diameter_m, max(try_cast(launch_mass AS DOUBLE)) AS launch_mass_t,
    max(try_cast(leo_capacity AS DOUBLE)) AS low_orbit_kg, max(try_cast(gto_capacity AS DOUBLE)) AS geostationary_kg
    FROM rockets GROUP BY 1)
SELECT u.rocket, coalesce(rocket_family, u.rocket) AS rocket_family, m.shortname AS maker, c.country AS maker_country,
    nullif(length_m, 0) AS length_m, nullif(diameter_m, 0) AS diameter_m, nullif(launch_mass_t, 0) AS launch_mass_t,
    nullif(low_orbit_kg, 0) AS low_orbit_kg, nullif(geostationary_kg, 0) AS geostationary_kg,
    n AS launches, round(100.0 * good / n, 1) AS success_pct, first AS first_launch, last AS last_launch
FROM used u LEFT JOIN known USING (rocket) LEFT JOIN organizations m ON m.code = rtrim(split_part(maker, '/', 1), '?')
LEFT JOIN country_of c ON c.state_code = m.statecode"""

OBJECT_SQL = f"""
SELECT object_id, norad_id, name,
    CASE WHEN t.kind = '{KINDS["P"]}' THEN
        nullif(trim(regexp_replace(name, '[ -]*(No\\.? *)?\\d[\\w.()/-]*( *\\(.*\\))?$', '')), '')
        END AS series,
    t.kind, l.launch_id, t.launch_date, launch_year, t.owner_code, p.operator AS owner,
    coalesce(c.country, 'Unknown') AS country, c.country_code, is_in_orbit, is_active, status, ended_on,
    orbit, perigee_km, apogee_km, inclination_deg, period_min
FROM object t LEFT JOIN launch l ON l.launch_id = t.launch_id LEFT JOIN country_of c ON c.state_code = t.state_code
LEFT JOIN dim_operator p ON p.operator_code = t.owner_code"""

# Every object counts from the year it flies on its own (debris: from the breakup) until the year it comes down.
ORBIT_YEAR_SQL = """
WITH moves AS (SELECT kind, coalesce(free_since_year, launch_year) AS year, 1 AS came, 0 AS went
    FROM object WHERE is_in_orbit OR was_in_orbit
    UNION ALL SELECT kind, ended_year, 0, 1 FROM object WHERE was_in_orbit),
years AS (SELECT unnest(range(1957, (SELECT max(year) + 1 FROM launch)))::INTEGER AS year),
kinds AS (SELECT DISTINCT kind FROM object)
SELECT y.year, k.kind, coalesce(sum(came), 0)::BIGINT AS added, coalesce(sum(went), 0)::BIGINT AS gone,
    sum(coalesce(sum(came), 0) - coalesce(sum(went), 0)) OVER (PARTITION BY k.kind ORDER BY y.year)::BIGINT AS in_orbit
FROM years y CROSS JOIN kinds k LEFT JOIN moves m ON m.year = y.year AND m.kind = k.kind GROUP BY 1, 2"""

COUNTRY_YEAR_SQL = """
SELECT country, year, any_value(country_code) AS country_code, count(*) AS launches,
    count(*) FILTER (is_success) AS successes, count(*) FILTER (NOT is_success) AS failures,
    round(sum(payload_kg) / 1000, 1) AS payload_t, sum(satellites)::BIGINT AS satellites,
    round(100.0 * count(*) / sum(count(*)) OVER (PARTITION BY year), 1) AS pct_of_world
FROM fct_launch GROUP BY 1, 2"""

COUNTRY_SQL = f"""
WITH now AS (SELECT max(year) AS year FROM fct_launch),
flown AS (SELECT country, count(*) AS launches, count(*) FILTER (f.year = now.year) AS launches_this_year,
    count(*) FILTER (f.year = now.year - 1) AS launches_last_year,
    round(100.0 * count(*) FILTER (is_success) / count(*), 1) AS success_pct, min(launch_date) AS first_launch
    FROM fct_launch f, now GROUP BY 1),
owned AS (SELECT country, count(*) FILTER (kind = '{KINDS["P"]}' AND arrived) AS satellites_ever,
    count(*) FILTER (is_active) AS active_satellites, count(*) FILTER (is_in_orbit) AS objects_in_orbit,
    count(*) FILTER (is_in_orbit AND kind <> '{KINDS["P"]}') AS debris_in_orbit,
    min(launch_date) FILTER (kind = '{KINDS["P"]}' AND arrived) AS first_satellite
    FROM (SELECT *, launch_id IN (SELECT launch_id FROM fct_launch WHERE is_success) AS arrived FROM fct_object)
    GROUP BY 1),
codes AS (SELECT country, any_value(country_code) AS country_code FROM country_of GROUP BY 1),
together AS (SELECT country, coalesce(launches, 0) AS launches, coalesce(launches_this_year, 0) AS launches_this_year,
    coalesce(launches_last_year, 0) AS launches_last_year, success_pct, first_launch,
    coalesce(satellites_ever, 0) AS satellites_ever, coalesce(active_satellites, 0) AS active_satellites,
    coalesce(objects_in_orbit, 0) AS objects_in_orbit, coalesce(debris_in_orbit, 0) AS debris_in_orbit, first_satellite
    FROM flown FULL JOIN owned USING (country))
SELECT country, country_code, (SELECT year FROM now) AS this_year, together.* EXCLUDE (country),
    rank() OVER (ORDER BY launches_this_year DESC) AS rank_launches_this_year,
    rank() OVER (ORDER BY active_satellites DESC) AS rank_active_satellites
FROM together LEFT JOIN codes USING (country) WHERE country <> 'Unknown'"""
