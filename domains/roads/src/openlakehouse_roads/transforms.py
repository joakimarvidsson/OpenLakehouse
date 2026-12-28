"""SQL and code tables of the roads pipeline. The codes of the crash files changed several times since 1975, so each
table says for which years it holds. Source: FARS Analytic Reference Guide 1975 to 2006, and the Analytical User's
Manual of the newer years, both of the NHTSA."""

from __future__ import annotations

from openlakehouse.pipelines import us_states

STATES = dict(
    zip(
        range(1, 57),
        "AL AK - AZ AR CA - CO CT DE DC FL GA - HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC "
        "ND OH OK OR PA - RI SC SD TN TX UT VT VA - WA WV WI WY".split(),
        strict=True,
    )
)
# Counties that got another number, or joined another one: the crashes stand at the county that there is today.
COUNTIES = {
    "12025": "12086",  # Dade is Miami-Dade
    "46113": "46102",  # Shannon is Oglala Lakota
    "46131": "46071",  # Washabaugh joined Jackson
    "13510": "13215",  # Columbus joined Muscogee
    "29193": "29186",  # Sainte Genevieve
    "51515": "51019",  # Bedford (city) joined Bedford
    "51780": "51083",  # South Boston joined Halifax
}
PEDESTRIAN, CYCLIST, MOTORCYCLIST = "pedestrian", "cyclist", "motorcyclist"
CAR, LIGHT_TRUCK, LARGE_TRUCK, BUS = "in a car", "in an SUV, pickup or van", "in a large truck", "in a bus"
OTHER_VEHICLE, OTHER_PERSON = "in another vehicle", "other person"
ROAD_USERS = (
    CAR,
    LIGHT_TRUCK,
    MOTORCYCLIST,
    PEDESTRIAN,
    CYCLIST,
    LARGE_TRUCK,
    BUS,
    OTHER_VEHICLE,
    OTHER_PERSON,
)
AGES = ("0-14", "15-24", "25-44", "45-64", "65-74", "75 and older")
LIGHTS = ("daylight", "dark", "dark, lit road", "dawn or dusk")
WEATHERS = ("no rain or snow", "rain", "snow", "sleet or ice", "fog", "wind or dust")
SEXES = ("male", "female")
RECALL_KINDS = {"V": "vehicle", "E": "equipment", "T": "tire", "C": "child seat"}
STARTED_BY = {"MFR": "manufacturer", "ODI": "NHTSA, a defect", "OVSC": "NHTSA, a safety standard"}


def _lookup(column: str, names: dict, other: str = "NULL") -> str:
    cases = " ".join(f"WHEN '{k}' THEN '{v}'" for k, v in names.items() if v != "-")
    return f"CASE {column} {cases} ELSE {other} END"


# Who somebody was. In a vehicle: 1 driver, 2 passenger, 9 one of them. 3 sat in a parked vehicle.
_ROAD_USER = f"""CASE
    WHEN per_typ = CASE WHEN year < 1982 THEN 3 ELSE 5 END THEN '{PEDESTRIAN}'
    WHEN CASE WHEN year < 1982 THEN per_typ = 4 ELSE per_typ IN (6, 7) END THEN '{CYCLIST}'
    WHEN per_typ NOT IN (1, 2, 9) THEN '{OTHER_PERSON}'
    WHEN year < 1982 THEN CASE
        WHEN body_typ BETWEEN 1 AND 9 THEN '{CAR}'
        WHEN body_typ BETWEEN 15 AND 18 THEN '{MOTORCYCLIST}'
        WHEN body_typ BETWEEN 25 AND 29 THEN '{BUS}'
        WHEN body_typ IN (43, 50, 51, 52) THEN '{LIGHT_TRUCK}'
        WHEN body_typ BETWEEN 53 AND 59 THEN '{LARGE_TRUCK}'
        ELSE '{OTHER_VEHICLE}' END
    WHEN year < 1991 THEN CASE
        WHEN body_typ BETWEEN 1 AND 11 THEN '{CAR}'
        WHEN body_typ BETWEEN 20 AND 29 THEN '{MOTORCYCLIST}'
        WHEN body_typ BETWEEN 30 AND 39 THEN '{BUS}'
        WHEN body_typ = 12 OR body_typ BETWEEN 40 AND 69 THEN '{LIGHT_TRUCK}'
        WHEN body_typ BETWEEN 70 AND 78 AND body_typ NOT IN (73, 77) THEN '{LARGE_TRUCK}'
        ELSE '{OTHER_VEHICLE}' END
    WHEN body_typ BETWEEN 1 AND 11 OR body_typ IN (13, 17) THEN '{CAR}'
    WHEN body_typ BETWEEN 80 AND 89 THEN '{MOTORCYCLIST}'
    WHEN body_typ BETWEEN 50 AND 59 THEN '{BUS}'
    WHEN body_typ BETWEEN 12 AND 49 THEN '{LIGHT_TRUCK}'
    WHEN body_typ BETWEEN 60 AND 79 THEN '{LARGE_TRUCK}'
    ELSE '{OTHER_VEHICLE}' END"""
# 99 was "unknown" until 2008, and is an age since then.
_AGE = f"""CASE
    WHEN age >= CASE WHEN year < 2009 THEN 99 ELSE 130 END OR age IS NULL THEN NULL
    WHEN age < 15 THEN '{AGES[0]}' WHEN age < 25 THEN '{AGES[1]}' WHEN age < 45 THEN '{AGES[2]}'
    WHEN age < 65 THEN '{AGES[3]}' WHEN age < 75 THEN '{AGES[4]}' ELSE '{AGES[5]}' END"""

# One row for each person who died in the crashes of a year. Never stored.
PEOPLE_SQL = f"""
SELECT year, st_case, {_ROAD_USER} AS road_user, {_AGE} AS age_group,
       CASE sex WHEN 1 THEN 'male' WHEN 2 THEN 'female' END AS sex
FROM (SELECT year, st_case::BIGINT AS st_case, per_typ::INT AS per_typ, coalesce(try_cast(body_typ AS INT), 99) AS body_typ,
             try_cast(age AS INT) AS age, try_cast(sex AS INT) AS sex
      FROM deaths_raw)"""  # noqa: E501, S608
DEATHS_SQL = """
SELECT p.year, c.state_code, p.road_user, p.age_group, p.sex, count(*) AS deaths
FROM people p JOIN crashes c USING (year, st_case) GROUP BY ALL ORDER BY ALL"""

_WEATHER = f"""CASE
    WHEN weather IN (1, 10) OR weather = 7 AND year < 1980 THEN '{WEATHERS[0]}'
    WHEN weather = 2 OR weather = 6 AND year < 2007 THEN '{WEATHERS[1]}'
    WHEN weather IN (4, 11) THEN '{WEATHERS[2]}'
    WHEN weather IN (3, 12) OR weather = 7 AND year < 2007 THEN '{WEATHERS[3]}'
    WHEN weather = 5 THEN '{WEATHERS[4]}'
    WHEN weather IN (6, 7) THEN '{WEATHERS[5]}' END"""
_LIGHT = f"""CASE
    WHEN lgt_cond = 1 THEN '{LIGHTS[0]}'
    WHEN lgt_cond = 2 OR lgt_cond = 6 AND year >= 2009 THEN '{LIGHTS[1]}'
    WHEN lgt_cond = 3 THEN '{LIGHTS[2]}'
    WHEN lgt_cond IN (4, 5) OR lgt_cond = 6 AND year < 1980 THEN '{LIGHTS[3]}' END"""
_AREA = """CASE
    WHEN year < 1987 THEN CASE land_use WHEN 1 THEN 'city' WHEN 2 THEN 'country' END
    WHEN year < 2015 THEN CASE WHEN road_fnc BETWEEN 1 AND 9 THEN 'country'
                               WHEN road_fnc BETWEEN 11 AND 19 THEN 'city' END
    ELSE CASE rur_urb WHEN 1 THEN 'country' WHEN 2 THEN 'city' END END"""
_HAS_PLACE = "lat BETWEEN 17 AND 72 AND lon BETWEEN -180 AND -64"
_NUMBERS = "county month day hour lgt_cond weather persons ve_forms land_use road_fnc rur_urb".split()
_DRAWS = " + ".join(f"(try_cast(a{i} AS INT) >= 8)::INT" for i in range(1, 11))

CRASHES_SQL = f"""
WITH typed AS (
    SELECT year, st_case::BIGINT AS st_case, state::INT AS state, fatals::INT AS fatals,
           {", ".join(f"try_cast({c} AS INT) AS {c}" for c in _NUMBERS)},
           try_cast(latitude AS DOUBLE) AS lat, try_cast(longitud AS DOUBLE) AS lon
    FROM crashes_raw
), who AS (
    SELECT st_case, count(*) AS deaths,
           count(*) FILTER (road_user = '{PEDESTRIAN}') AS pedestrians,
           count(*) FILTER (road_user = '{CYCLIST}') AS cyclists,
           count(*) FILTER (road_user = '{MOTORCYCLIST}') AS motorcyclists
    FROM people GROUP BY 1
), cars AS (
    SELECT st_case::BIGINT AS st_case,
           bool_or(try_cast(hit_run AS INT) BETWEEN 1 AND 5) AS hit_and_run,
           CASE WHEN any_value(year) >= 2009 THEN bool_or(try_cast(speedrel AS INT) BETWEEN 1 AND 5) END AS speeding
    FROM vehicles_raw GROUP BY 1
), drunk AS (SELECT st_case::BIGINT AS st_case, ({_DRAWS}) / 10.0 AS share FROM alcohol_raw)
SELECT t.year * 1000000 + t.st_case AS crash_id,
       t.year,
       CASE WHEN month BETWEEN 1 AND 12 THEN make_date(t.year, month, 1) END AS month,
       try_cast(printf('%04d-%02d-%02d', t.year, month, day) AS DATE) AS day,
       CASE WHEN hour BETWEEN 0 AND 23 THEN hour END AS hour,
       {_lookup("state", STATES)} AS state_code,
       {_lookup("printf('%02d%03d', state, county)", COUNTIES, "CASE WHEN county BETWEEN 1 AND 899 THEN printf('%02d%03d', state, county) END")} AS county_code,
       CASE WHEN {_HAS_PLACE} THEN round(lat, 5) END AS latitude,
       CASE WHEN {_HAS_PLACE} THEN round(lon, 5) END AS longitude,
       {_AREA} AS area,
       {_LIGHT} AS light,
       {_WEATHER} AS weather,
       ve_forms::BIGINT AS vehicles,
       persons::BIGINT AS people,
       t.fatals::BIGINT AS deaths,
       coalesce(who.pedestrians, 0) AS pedestrian_deaths,
       coalesce(who.cyclists, 0) AS cyclist_deaths,
       coalesce(who.motorcyclists, 0) AS motorcyclist_deaths,
       CASE WHEN t.year >= 1982 THEN coalesce(drunk.share, 0) * 100 END::DOUBLE AS drunk_driver_pct,
       coalesce(cars.hit_and_run, false) AS hit_and_run,
       CASE WHEN t.year >= 2009 THEN coalesce(cars.speeding, false) END AS speeding,
       t.st_case,
       coalesce(who.deaths, 0) AS counted
FROM typed t LEFT JOIN who USING (st_case) LEFT JOIN cars USING (st_case) LEFT JOIN drunk USING (st_case)
ORDER BY crash_id"""  # noqa: E501, S608

_KIND = _lookup("kind", RECALL_KINDS, "'other'")
RECALLED_SQL = f"""
SELECT DISTINCT campaign AS recall_id, strptime(reported_on, '%Y%m%d')::DATE AS reported_on, {_KIND} AS kind,
       upper(make) AS make, upper(model) AS model,
       CASE WHEN try_cast(model_year AS INT) BETWEEN 1900 AND 2100 THEN model_year::INT END AS model_year
FROM recalls_raw ORDER BY 1, 4, 5, 6"""  # noqa: S608
RECALLS_SQL = f"""
SELECT campaign AS recall_id,
       strptime(max(reported_on), '%Y%m%d')::DATE AS reported_on,
       left(max(reported_on), 4)::INT AS year,
       try_strptime(max(owners_told_on), '%Y%m%d')::DATE AS owners_told_on,
       max({_KIND}) AS kind,
       max(manufacturer) AS manufacturer,
       string_agg(DISTINCT upper(make), ', ' ORDER BY upper(make)) AS makes,
       lower(min(trim(split_part(component, ':', 1)))) AS component,
       lower(string_agg(DISTINCT component, '; ' ORDER BY component)) AS components,
       max(units::BIGINT) AS units,
       max({_lookup("started_by", STARTED_BY)}) AS started_by,
       max(standard) AS standard,
       bool_or(do_not_drive = 'Yes') AS do_not_drive,
       bool_or(park_outside = 'Yes') AS park_outside,
       max(defect) AS defect, max(consequence) AS consequence, max(remedy) AS remedy
FROM recalls_raw GROUP BY campaign ORDER BY 1"""  # noqa: S608

# ---------------------------------------------------------------------------------------------- Gold
_SUMS = f"""count(*) AS crashes,
    sum(deaths)::BIGINT AS deaths,
    sum(pedestrian_deaths)::BIGINT AS pedestrian_deaths,
    sum(cyclist_deaths)::BIGINT AS cyclist_deaths,
    sum(motorcyclist_deaths)::BIGINT AS motorcyclist_deaths,
    round(sum(deaths * drunk_driver_pct) / 100)::BIGINT AS drunk_driver_deaths,
    round(sum(deaths * drunk_driver_pct) / nullif(sum(deaths), 0), 1) AS drunk_driver_pct,
    sum(deaths) FILTER (speeding)::BIGINT AS speeding_deaths,
    sum(deaths) FILTER (hit_and_run)::BIGINT AS hit_and_run_deaths,
    round(100 * sum(deaths) FILTER (light IN ('{LIGHTS[1]}', '{LIGHTS[2]}')) / nullif(sum(deaths), 0), 1) AS dark_pct,
    round(100 * sum(deaths) FILTER (area = 'country')
          / nullif(sum(deaths) FILTER (area IS NOT NULL), 0), 1) AS country_pct"""
# Only the people of states with a deadly crash in the file count: both parts of a rate are about the same places.
_RATE = "round(1e5 * deaths / population, 2) AS deaths_per_100k"
YEAR_SQL = f"""
WITH by_year AS (SELECT year, {_SUMS} FROM {{crash}} GROUP BY 1),
who AS (
    SELECT year, sum(population)::BIGINT AS population FROM {{people}}
    SEMI JOIN {{crash}} USING (state_code, year) GROUP BY 1
)
SELECT *, {_RATE} FROM by_year LEFT JOIN who USING (year) ORDER BY year"""  # noqa: S608
MONTH_SQL = """
SELECT month, year, count(*) AS crashes, sum(deaths)::BIGINT AS deaths,
       sum(pedestrian_deaths)::BIGINT AS pedestrian_deaths, sum(motorcyclist_deaths)::BIGINT AS motorcyclist_deaths,
       round(sum(deaths) / day(last_day(month)), 1) AS deaths_per_day
FROM {crash} WHERE month IS NOT NULL GROUP BY 1, 2 ORDER BY 1"""
STATE_NAMES = {code: name for code, (name, _, _) in us_states.STATES.items()}
STATE_YEAR_SQL = f"""
WITH by_state AS (
    SELECT state_code, year, {_lookup("state_code", STATE_NAMES)} AS state_name, {_SUMS} FROM {{crash}} GROUP BY 1, 2
)
SELECT *, {_RATE} FROM by_state LEFT JOIN {{people}} USING (state_code, year) ORDER BY state_code, year"""  # noqa: S608
COUNTY_YEAR_SQL = """
SELECT county_code, year, any_value(state_code) AS state_code, count(*) AS crashes, sum(deaths)::BIGINT AS deaths,
       sum(pedestrian_deaths)::BIGINT AS pedestrian_deaths
FROM {crash} WHERE county_code IS NOT NULL GROUP BY 1, 2 ORDER BY 1, 2"""
DEATHS_YEAR_SQL = """
SELECT year, road_user, coalesce(age_group, 'unknown') AS age_group, coalesce(sex, 'unknown') AS sex,
       sum(deaths)::BIGINT AS deaths
FROM {deaths} GROUP BY 1, 2, 3, 4 ORDER BY 1, 2, 3, 4"""
_WHOLE = "year < (SELECT max(year) FROM {recalls}) AS is_whole"
RECALL_YEAR_SQL = f"""
SELECT year, kind, {_WHOLE}, count(*) AS recalls, sum(units)::BIGINT AS units,
       count(*) FILTER (do_not_drive) AS do_not_drive_recalls
FROM {{recalls}} GROUP BY 1, 2 ORDER BY 1, 2"""  # noqa: S608
MAKER_YEAR_SQL = f"""
SELECT manufacturer, year, {_WHOLE}, count(*) AS recalls, sum(units)::BIGINT AS units
FROM {{recalls}} WHERE kind = 'vehicle' AND manufacturer IS NOT NULL GROUP BY 1, 2 ORDER BY 1, 2"""  # noqa: S608
