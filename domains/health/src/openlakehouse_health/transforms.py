"""What the codes of the source mean, and the SQL from Bronze to Gold."""

from __future__ import annotations

# Code of a measure in the source: (our name, title). One that is new keeps its code and title.
MEASURES = {
    "ACCESS2": ("uninsured", "No health insurance"),
    "ARTHRITIS": ("arthritis", "Arthritis"),
    "BINGE": ("binge_drinking", "Binge drinking"),
    "BPHIGH": ("high_blood_pressure", "High blood pressure"),
    "BPMED": ("blood_pressure_medicine", "Takes medicine for high blood pressure"),
    "CANCER": ("cancer", "Cancer, ever, without most skin cancers"),
    "CASTHMA": ("asthma", "Asthma"),
    "CHD": ("heart_disease", "Coronary heart disease"),
    "CHECKUP": ("yearly_checkup", "Checkup in the last year"),
    "CHOLSCREEN": ("cholesterol_screening", "Cholesterol screening"),
    "COGNITION": ("cognitive_disability", "Cognitive disability"),
    "COLON_SCREEN": ("colorectal_screening", "Colorectal cancer screening"),
    "COPD": ("copd", "COPD, a chronic disease of the lungs"),
    "CSMOKING": ("smoking", "Smoking cigarettes"),
    "DENTAL": ("dentist_visit", "Visit to a dentist in the last year"),
    "DEPRESSION": ("depression", "Depression, ever"),
    "DIABETES": ("diabetes", "Diabetes"),
    "DISABILITY": ("any_disability", "Any disability"),
    "EMOTIONSPT": ("no_emotional_support", "Too little emotional support"),
    "FOODINSECU": ("food_insecurity", "Food insecurity"),
    "FOODSTAMP": ("food_stamps", "Received food stamps"),
    "GHLTH": ("poor_health", "Fair or poor health"),
    "HEARING": ("hearing_disability", "Hearing disability"),
    "HIGHCHOL": ("high_cholesterol", "High cholesterol"),
    "HOUSINSECU": ("housing_insecurity", "Housing insecurity"),
    "INDEPLIVE": ("independent_living_disability", "Cannot do errands alone"),
    "LACKTRPT": ("no_transportation", "No reliable transportation"),
    "LONELINESS": ("loneliness", "Loneliness"),
    "LPA": ("inactivity", "No physical activity in leisure time"),
    "MAMMOUSE": ("mammography", "Mammography"),
    "MHLTH": ("mental_distress", "Frequent mental distress"),
    "MOBILITY": ("mobility_disability", "Mobility disability"),
    "OBESITY": ("obesity", "Obesity"),
    "PHLTH": ("physical_distress", "Frequent physical distress"),
    "SELFCARE": ("self_care_disability", "Self-care disability"),
    "SHUTUTILITY": ("utility_shutoff", "Threat of utilities being shut off"),
    "SLEEP": ("short_sleep", "Sleeps less than 7 hours"),
    "STROKE": ("stroke", "Stroke, ever"),
    "TEETHLOST": ("all_teeth_lost", "All teeth lost"),
    "VISION": ("vision_disability", "Vision disability"),
}
# Measures whose share is better when it is high. For the others low is better, except for those in NEITHER.
HIGH_IS_BETTER = (
    "yearly_checkup",
    "cholesterol_screening",
    "colorectal_screening",
    "dentist_visit",
    "mammography",
    "blood_pressure_medicine",
)
NEITHER = ("food_stamps",)
# Not about all adults
ONLY = {
    "all_teeth_lost": "adults aged 65 or older",
    "uninsured": "adults aged 18 to 64",
    "blood_pressure_medicine": "adults with high blood pressure",
    "high_cholesterol": "adults who have ever been screened",
    "colorectal_screening": "adults aged 45 to 75",
    "mammography": "women aged 50 to 74",
}

# Drug: (as in the source, title, what it is)
DRUGS = {
    "any": ("Number of Drug Overdose Deaths", "Any drug", "All deaths from an overdose, of whatever drug"),
    "opioids": ("Opioids (T40.0-T40.4,T40.6)", "Opioids", "Heroin, fentanyl, methadone and prescription opioids"),
    "synthetic_opioids": (
        "Synthetic opioids, excl. methadone (T40.4)",
        "Synthetic opioids, mostly fentanyl",
        "Fentanyl and others made in a laboratory, without methadone",
    ),
    "heroin": ("Heroin (T40.1)", "Heroin", "Heroin"),
    "prescription_opioids": (
        "Natural & semi-synthetic opioids (T40.2)",
        "Prescription opioids",
        "Natural and semi-synthetic opioids such as oxycodone, hydrocodone and morphine",
    ),
    "methadone": ("Methadone (T40.3)", "Methadone", "Methadone"),
    "cocaine": ("Cocaine (T40.5)", "Cocaine", "Cocaine"),
    "stimulants": (
        "Psychostimulants with abuse potential (T43.6)",
        "Stimulants, mostly methamphetamine",
        "Methamphetamine and similar stimulants, without cocaine",
    ),
}
# Indicators that add up others, or that are not deaths from an overdose
OTHER_INDICATORS = (
    "Number of Deaths",
    "Percent with drugs specified",
    "Natural & semi-synthetic opioids, incl. methadone (T40.2, T40.3)",
    "Natural, semi-synthetic, & synthetic opioids, incl. methadone (T40.2-T40.4)",
)

# Cause: whether it is a part of another one in the list
PART_OF = {
    "Drug overdose": "Mostly unintentional injuries, some suicide and homicide",
    "Firearm-related injury": "Mostly suicide and homicide",
    "Falls, ages 65 and over": "Unintentional injuries. Rates are of people aged 65 and older only",
}
AGES = {
    "rate_age_1_4": "1 to 4",
    "rate_age_5_14": "5 to 14",
    "rate_age_15_24": "15 to 24",
    "rate_age_25_34": "25 to 34",
    "rate_age_35_44": "35 to 44",
    "rate_age_45_54": "45 to 54",
    "rate_age_55_64": "55 to 64",
    "rate_65_74": "65 to 74",
    "rate_age_75_84": "75 to 84",
    "rate_age_85_plus": "85 and over",
}
STATES = {
    "AK": "Alaska", "AL": "Alabama", "AR": "Arkansas", "AZ": "Arizona", "CA": "California", "CO": "Colorado",
    "CT": "Connecticut", "DC": "District of Columbia", "DE": "Delaware", "FL": "Florida", "GA": "Georgia",
    "HI": "Hawaii", "IA": "Iowa", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "KS": "Kansas", "KY": "Kentucky",
    "LA": "Louisiana", "MA": "Massachusetts", "MD": "Maryland", "ME": "Maine", "MI": "Michigan", "MN": "Minnesota",
    "MO": "Missouri", "MS": "Mississippi", "MT": "Montana", "NC": "North Carolina", "ND": "North Dakota",
    "NE": "Nebraska", "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NV": "Nevada", "NY": "New York",
    "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island",
    "SC": "South Carolina", "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VA": "Virginia",
    "VT": "Vermont", "WA": "Washington", "WI": "Wisconsin", "WV": "West Virginia", "WY": "Wyoming",
}  # fmt: skip


def _values(rows: list[tuple], columns: str) -> str:
    def text(v: object) -> str:
        return "NULL::VARCHAR" if v is None else "'" + str(v).replace("'", "''") + "'"

    return f"(VALUES {', '.join('(' + ', '.join(map(text, r)) + ')' for r in rows)}) t({columns})"


_DRUGS = _values([(key, theirs) for key, (theirs, _, _) in DRUGS.items()], "drug, indicator")
_GROUPS = _values(
    [("rate_overall", "everybody", None, None)]
    + [("rate_sex_female", "sex", "women", None), ("rate_sex_male", "sex", "men", None)]
    + [(c, "age", age, None) for c, age in AGES.items()]
    + [("rate_" + name.lower().replace(" ", "_"), "state", name, code) for code, name in STATES.items()],
    "theirs, breakdown, people, state_code",
)
_HIGH, _NEITHER = (", ".join(f"'{m}'" for m in some) for some in (HIGH_IS_BETTER, NEITHER))
_ONLY = _values(list(ONLY.items()), "measure, only_of")
_MEASURES = _values([(code, name, title) for code, (name, title) in MEASURES.items()], "measureid, name, title")

# ---------------------------------------------------------------------------------------------- Silver
MEASURES_SQL = f"""
SELECT lpad(locationid, 5, '0') AS county_code, coalesce(name, lower(measureid)) AS measure, year::INT AS year,
    stateabbr AS state_code, statedesc AS state, trim(locationname) AS county,
    coalesce(title, short_question_text) AS title, measure AS description, category,
    max(data_value::DOUBLE) FILTER (datavaluetypeid = 'AgeAdjPrv') AS pct,
    max(low_confidence_limit::DOUBLE) FILTER (datavaluetypeid = 'AgeAdjPrv') AS low_pct,
    max(high_confidence_limit::DOUBLE) FILTER (datavaluetypeid = 'AgeAdjPrv') AS high_pct,
    max(data_value::DOUBLE) FILTER (datavaluetypeid = 'CrdPrv') AS crude_pct,
    max(replace(totalpopulation, ',', '')::BIGINT) AS population,
    max(replace(totalpop18plus, ',', '')::BIGINT) AS adults,
    max(regexp_extract(geolocation, '\\((-?[\\d.]+) (-?[\\d.]+)\\)', 2)::DOUBLE) AS latitude,
    max(regexp_extract(geolocation, '\\((-?[\\d.]+) (-?[\\d.]+)\\)', 1)::DOUBLE) AS longitude
FROM county_measures_raw LEFT JOIN {_MEASURES} USING (measureid) WHERE stateabbr <> 'US' GROUP BY ALL
"""  # noqa: S608
# The country, which has a row like a county. Some measures were not asked in all states
USA_SQL = f"""
SELECT coalesce(name, lower(measureid)) AS measure,
    max(data_value::DOUBLE) FILTER (datavaluetypeid = 'AgeAdjPrv') AS usa_pct,
    max(data_value::DOUBLE) FILTER (datavaluetypeid = 'CrdPrv') AS usa_crude_pct
FROM county_measures_raw LEFT JOIN {_MEASURES} USING (measureid) WHERE stateabbr = 'US' GROUP BY 1
"""  # noqa: S608
_MONTH_END = "last_day(strptime(year || ' ' || month, '{}')::DATE)"
OVERDOSES_SQL = f"""
SELECT state AS area_code, {_MONTH_END.format("%Y %B")} AS month_end, drug, state_name AS area,
    data_value::DOUBLE::BIGINT AS reported_deaths, predicted_value::DOUBLE::BIGINT AS estimated_deaths,
    percent_pending_investigation::DOUBLE AS pending_pct, footnote AS note
FROM overdoses_raw JOIN {_DRUGS} USING (indicator)
WHERE period = '12 month-ending'
"""  # noqa: S608
# Two cities of Virginia that became a part of the county around them have a second row with the same number.
COUNTY_OVERDOSES_SQL = f"""
SELECT lpad(fips, 5, '0') AS county_code, {_MONTH_END.format("%Y %m")} AS month_end, st_abbrev AS state_code,
    trim(regexp_replace(countyname, '\\((CA|city)\\)', '')) AS county, state_name AS state,
    provisional_drug_overdose::DOUBLE::BIGINT AS deaths, coalesce(footnote LIKE 'One or more%', false) AS is_1_to_9
FROM county_overdoses_raw
QUALIFY row_number() OVER (PARTITION BY fips, year, month ORDER BY countyname LIKE '%(city)', countyname) = 1
"""  # noqa: S608
RATES_SQL = f"""
WITH long AS (
    UNPIVOT death_rates_raw
    ON COLUMNS(* EXCLUDE (year_and_quarter, time_period, cause_of_death, rate_type, unit))
    INTO NAME theirs VALUE rate
)
SELECT cause_of_death AS cause,
    last_day(make_date(left(year_and_quarter, 4)::INT, right(year_and_quarter, 1)::INT * 3, 1)) AS quarter_end,
    breakdown, coalesce(people, 'everybody') AS people, state_code,
    max(rate::DOUBLE) FILTER (rate_type = 'Age-adjusted') AS adjusted_rate,
    max(rate::DOUBLE) FILTER (rate_type = 'Crude') AS crude_rate
FROM long JOIN {_GROUPS} USING (theirs)
WHERE time_period = '12 months ending with quarter' GROUP BY ALL
"""  # noqa: S608

# ---------------------------------------------------------------------------------------------- Gold
COUNTY_SQL = """
WITH named AS (
    SELECT county_code, any_value(county) AS county, any_value(state_code) AS state_code, any_value(state) AS state,
        max(population) AS population, max(adults) AS adults, max(latitude) AS latitude, max(longitude) AS longitude,
        true AS has_measures
    FROM {measures} GROUP BY 1
    UNION ALL
    SELECT county_code, any_value(county), any_value(state_code), any_value(state), NULL, NULL, NULL, NULL, false
    FROM {county_overdoses} WHERE county_code NOT IN (SELECT county_code FROM {measures}) GROUP BY 1
)
SELECT county_code, county || ', ' || state AS place, * EXCLUDE (county_code) FROM named ORDER BY 1
"""
MEASURE_SQL = f"""
SELECT measure, any_value(title) AS title, any_value(description) AS description, any_value(category) AS category,
    CASE WHEN measure IN ({_HIGH}) THEN 'high' WHEN measure IN ({_NEITHER}) THEN NULL
        ELSE 'low' END AS better,
    coalesce(any_value(only_of), 'adults') AS share_of, max(year) AS year, any_value(usa_pct) AS usa_pct,
    any_value(usa_crude_pct) AS usa_crude_pct, count(pct) AS counties,
    sum(pct * adults) FILTER (pct IS NOT NULL) / sum(adults) FILTER (pct IS NOT NULL) AS mean_pct,
    median(pct) AS median_pct,
    count(DISTINCT state_code) FILTER (pct IS NOT NULL) AS states
FROM {{measures}} m JOIN {{usa}} u USING (measure) LEFT JOIN {_ONLY} USING (measure)
GROUP BY measure ORDER BY measure
"""  # noqa: S608
_MEAN = "SELECT measure, sum(pct * adults) / sum(adults) AS mean_pct FROM {measures} WHERE pct IS NOT NULL GROUP BY 1"
COUNTY_MEASURE_SQL = f"""
SELECT county_code, measure, county || ', ' || state AS place, year, state_code,
    pct, low_pct, high_pct, crude_pct, pct - mean_pct AS above_mean,
    rank() OVER (PARTITION BY measure ORDER BY pct DESC) AS rank_highest,
    count(*) OVER (PARTITION BY measure) AS counties
FROM {{measures}} JOIN ({_MEAN}) USING (measure) WHERE pct IS NOT NULL ORDER BY measure, county_code
"""  # noqa: S608
STATE_MEASURE_SQL = f"""
WITH states AS (
    SELECT state_code, measure, max(year) AS year, sum(pct * adults) / sum(adults) AS pct,
        sum(crude_pct * adults) / sum(adults) AS crude_pct, count(*) AS counties
    FROM {{measures}} WHERE pct IS NOT NULL AND adults > 0 GROUP BY 1, 2
)
SELECT state_code, measure, year, pct, crude_pct, pct - mean_pct AS above_mean,
    rank() OVER (PARTITION BY measure ORDER BY pct DESC) AS rank_highest,
    count(*) OVER (PARTITION BY measure) AS states, counties
FROM states JOIN ({_MEAN}) USING (measure) ORDER BY measure, state_code
"""  # noqa: S608
_CHANGE = """
    lag(deaths, 12) OVER w AS deaths_year_before,
    round(100.0 * (deaths - lag(deaths, 12) OVER w) / nullif(lag(deaths, 12) OVER w, 0), 1) AS change_pct"""
# The state of New York is told without its city, which has rows like a state.
OVERDOSE_SQL = f"""
WITH areas AS (
    SELECT CASE area_code WHEN 'YC' THEN 'NY' ELSE area_code END AS state_code, month_end, drug,
        CASE WHEN count(reported_deaths) = count(*) THEN sum(coalesce(estimated_deaths, reported_deaths))::BIGINT
            END AS deaths,
        CASE WHEN count(reported_deaths) = count(*) THEN sum(reported_deaths)::BIGINT END AS reported_deaths,
        max(pending_pct) AS pending_pct
    FROM {{overdoses}} WHERE area_code <> 'US' GROUP BY ALL
)
SELECT * FROM (
    SELECT state_code, month_end, drug, deaths, reported_deaths,{_CHANGE}, pending_pct
    FROM areas WINDOW w AS (PARTITION BY state_code, drug ORDER BY month_end)
) WHERE deaths IS NOT NULL ORDER BY month_end, state_code, drug
"""  # noqa: S608
USA_OVERDOSE_SQL = f"""
WITH usa AS (
    SELECT month_end, drug, coalesce(estimated_deaths, reported_deaths) AS deaths, reported_deaths, pending_pct
    FROM {{overdoses}} WHERE area_code = 'US' AND reported_deaths IS NOT NULL
)
SELECT month_end, drug, deaths, reported_deaths,{_CHANGE},
    round(100.0 * deaths / max(deaths) FILTER (drug = 'any') OVER (PARTITION BY month_end), 1) AS pct_of_all,
    pending_pct
FROM usa WINDOW w AS (PARTITION BY drug ORDER BY month_end) ORDER BY month_end, drug
"""  # noqa: S608
COUNTY_OVERDOSE_SQL = f"""
SELECT * FROM (
    SELECT county_code, month_end, county || ', ' || state AS place, state_code, deaths, is_1_to_9,{_CHANGE}
    FROM {{county_overdoses}} WINDOW w AS (PARTITION BY county_code ORDER BY month_end)
) WHERE deaths IS NOT NULL OR is_1_to_9 ORDER BY month_end, county_code
"""  # noqa: S608
RATE_SQL = """
SELECT cause, quarter_end, breakdown, people, adjusted_rate, crude_rate,
    lag(coalesce(adjusted_rate, crude_rate), 4) OVER (PARTITION BY cause, breakdown, people ORDER BY quarter_end)
        AS rate_year_before,
    quarter_end = max(quarter_end) OVER (PARTITION BY cause, breakdown, people) AS is_newest
FROM {death_rates}
WHERE breakdown <> 'state' AND coalesce(adjusted_rate, crude_rate) IS NOT NULL ORDER BY ALL
"""
STATE_RATE_SQL = """
SELECT state_code, cause, quarter_end, adjusted_rate, crude_rate,
    lag(adjusted_rate, 4) OVER (PARTITION BY cause, state_code ORDER BY quarter_end) AS rate_year_before,
    rank() OVER (PARTITION BY cause, quarter_end ORDER BY adjusted_rate DESC) AS rank_highest,
    quarter_end = max(quarter_end) OVER (PARTITION BY cause, state_code) AS is_newest
FROM {death_rates} WHERE breakdown = 'state' AND adjusted_rate IS NOT NULL ORDER BY cause, quarter_end, state_code
"""
