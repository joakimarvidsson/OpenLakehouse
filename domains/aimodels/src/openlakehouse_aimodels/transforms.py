"""DuckDB SQL of the AI models pipeline (ADR-0194). Silver reads ``rows_raw`` (file, row_number, record as JSON). Gold
reads the Silver tables under their short names."""

from __future__ import annotations

from .source import METADATA


def _v(column: str, kind: str = "") -> str:
    """A value of the record. Text that is no number or date becomes empty."""
    text = f"""nullif(trim(record->>'$."{column}"'), '')"""
    if kind == "DATE":
        return f"try_cast(left({text}, 10) AS DATE)"
    if kind == "BIGINT":
        return f"try_cast(round(try_cast({text} AS DOUBLE)) AS BIGINT)"
    return f"try_cast({text} AS {kind})" if kind else text


def _from(file: str) -> str:
    return f"FROM rows_raw WHERE file = '{file}'"  # noqa: S608


# "Trend Micro,Hikvision Co., Ltd." are two names, not three.
_LIMITED = r"regexp_replace({}, ',\s*(Ltd|Inc|LLC|Limited)\b', '§\1', 'g')"


def names(expression: str) -> str:
    """A list of names from text with commas between them."""
    split = f"string_split({_LIMITED.format(expression)}, ',')"
    return (
        f"list_filter(list_transform({split}, lambda x: trim(replace(x, '§', ', '))), "
        "lambda x: x IS NOT NULL AND x <> '')"
    )


def country(expression: str) -> str:
    """The first country of a text, as the tables write it."""
    return f"(SELECT max(c.country) FROM country_names c WHERE c.theirs = trim(string_split({expression}, ',')[1]))"


_ACCESS = (
    "CASE WHEN {0} LIKE 'Open weights%' THEN 'open' WHEN {0} IS NULL OR {0} = 'Unknown' THEN 'unknown' "
    "ELSE 'closed' END"
)

_MODEL_COLUMNS = (
    "model, published_on, organizations, countries, sectors, domains, tasks, accessibility, access, code, parameters, "
    "active_parameters, base_model, hugging_face_id, is_notable, is_frontier, citations, compute_flop, "
    "compute_low_flop, compute_high_flop, finetune_flop, estimation_method, dataset_size, training_hours, hardware, "
    "chips, chip_hours, power_w, cost_usd, confidence, url"
)
MODELS_SQL = f"""
WITH listed AS (
  SELECT {_v("Model")} AS model, {_v("Publication date", "DATE")} AS published_on,
    {names(_v("Organization"))} AS organizations, {names(_v("Country (of organization)"))} AS countries,
    {names(_v("Organization categorization"))} AS sectors, {names(_v("Domain"))} AS domains,
    replace({_v("Task")}, ',', '; ') AS tasks, {_v("Model accessibility")} AS accessibility,
    CASE WHEN {_v("Model accessibility")} IS NULL AND {_v("Open model weights?")} = 'Yes' THEN 'open'
      WHEN {_v("Model accessibility")} IS NULL AND {_v("Open model weights?")} = 'No' THEN 'closed'
      ELSE {_ACCESS.format(_v("Model accessibility"))} END AS access,
    {_v("Training code accessibility")} AS code, {_v("Parameters", "BIGINT")} AS parameters,
    {_v("Active parameters", "BIGINT")} AS active_parameters, {_v("Base model")} AS base_model,
    {_v("Hugging Face developer id")} AS hugging_face_id, {_v("Notability criteria")} IS NOT NULL AS is_notable,
    coalesce({_v("Frontier model")} = 'True', false) AS is_frontier, {_v("Citations", "BIGINT")} AS citations,
    {_v("Training compute (FLOP)", "DOUBLE")} AS compute_flop,
    {_v("Training compute lower bound", "DOUBLE")} AS compute_low_flop,
    {_v("Training compute upper bound", "DOUBLE")} AS compute_high_flop,
    {_v("Finetune compute (FLOP)", "DOUBLE")} AS finetune_flop,
    {_v("Training compute estimation method")} AS estimation_method,
    {_v("Training dataset size (total)", "DOUBLE")} AS dataset_size,
    {_v("Training time (hours)", "DOUBLE")} AS training_hours, {_v("Training hardware")} AS hardware,
    {_v("Hardware quantity", "BIGINT")} AS chips, {_v("Training chip-hours", "DOUBLE")} AS chip_hours,
    {_v("Training power draw (W)", "DOUBLE")} AS power_w,
    {_v("Training compute cost (2023 USD)", "DOUBLE")} AS cost_usd, {_v("Confidence")} AS confidence,
    {_v("Link")} AS url
  {_from("ai_models/all_ai_models.csv")}
  QUALIFY row_number() OVER (PARTITION BY model ORDER BY {_v("Last modified")} DESC NULLS LAST, row_number) = 1
), tested AS (
  -- Versions of a model that only the results of benchmarks know, such as GPT-4o (May 2024)
  SELECT {_v("model_group")} AS model, {_v("date", "DATE")} AS published_on, {_v("organization")} AS organization,
    {_v("country")} AS country, {_v("accessibility")} AS accessibility
  {_from("benchmark_data/model_metadata.csv")}
  UNION ALL
  SELECT {_v("Model")}, {_v("date", "DATE")}, {_v("Organization")}, {_v("Country (of organization)")},
    {_v("Model accessibility")}
  {_from("benchmark_data/epoch_capabilities_index/eci_scores.csv")}
), versions AS (
  SELECT model, min(published_on) AS published_on, {names("max(organization)")} AS organizations,
    {names("max(country)")} AS countries, max(accessibility) FILTER (accessibility <> 'Unknown') AS accessibility
  FROM tested WHERE model IS NOT NULL AND model NOT IN (SELECT model FROM listed) GROUP BY 1
)
SELECT {_MODEL_COLUMNS} FROM listed WHERE model IS NOT NULL
UNION ALL BY NAME
SELECT model, published_on, organizations, countries, []::VARCHAR[] AS sectors, []::VARCHAR[] AS domains,
  accessibility, {_ACCESS.format("accessibility")} AS access, false AS is_notable, false AS is_frontier FROM versions
"""

HARDWARE_SQL = f"""
SELECT {_v("Hardware name")} AS hardware, {_v("Manufacturer")} AS manufacturer, {_v("Type")} AS kind,
  {_v("Release date", "DATE")} AS released_on, {_v("Release price (USD)", "DOUBLE")} AS price_usd,
  nullif({_v("Max performance", "DOUBLE")}, 0) AS best_ops,
  {_v("FP32 (single precision) performance (FLOP/s)", "DOUBLE")} AS fp32_flops,
  {_v("Tensor-FP16/BF16 performance (FLOP/s)", "DOUBLE")} AS fp16_flops,
  {_v("INT8 performance (OP/s)", "DOUBLE")} AS int8_ops,
  {_v("Memory (bytes)", "DOUBLE")} / 1e9 AS memory_gb,
  {_v("Memory bandwidth (byte/s)", "DOUBLE")} / 1e9 AS memory_gb_per_s, {_v("TDP (W)", "DOUBLE")} AS power_w,
  {_v("Foundry")} AS foundry, {_v("Process size (nm)", "DOUBLE")} AS process_nm,
  {_v("Transistors (millions)", "DOUBLE")} AS transistors_m, {_v("Link to datasheet")} AS url
{_from("ml_hardware.csv")}
QUALIFY row_number() OVER (PARTITION BY hardware ORDER BY row_number) = 1
"""

CLUSTERS_SQL = f"""
WITH c AS (
  SELECT {_v("Name")} AS name, row_number() OVER (PARTITION BY {_v("Name")} ORDER BY row_number) AS n,
    count(*) OVER (PARTITION BY {_v("Name")}) AS same, *
  {_from("gpu_clusters.csv")}
)
SELECT name || CASE WHEN same > 1 THEN ' ' || n ELSE '' END AS cluster,
  regexp_replace({_v("Owner")}, '\\s*#\\w+', '', 'g') AS owner,
  regexp_replace({_v("Users")}, '\\s*#\\w+', '', 'g') AS users, {_v("Sector")} AS sector,
  {_v("Certainty")} AS certainty, {country(_v("Country"))} AS country, {_v("Location")} AS place,
  {_v("latitude", "DOUBLE")} AS latitude, {_v("longitude", "DOUBLE")} AS longitude,
  {_v("First Operational Date", "DATE")} AS started_on, {_v("Chip type (primary)")} AS hardware,
  {_v("Total number of AI chips", "BIGINT")} AS chips, {_v("H100 equivalents", "DOUBLE")} AS h100_equivalents,
  {_v("Power Capacity (MW)", "DOUBLE")} AS power_mw, {_v("Hardware Cost", "DOUBLE")} AS hardware_cost_usd
FROM c
"""

DATA_CENTERS_SQL = f"""
SELECT {_v("Name")} AS data_center, regexp_replace({_v("Owner")}, '\\s*#\\w+', '', 'g') AS owner,
  regexp_extract({_v("Owner")}, '#(\\w+)', 1) AS owner_certainty,
  regexp_replace({_v("Users")}, '\\s*#\\w+', '', 'g') AS users,
  regexp_replace({_v("Project")}, '\\s*#\\w+', '', 'g') AS project,
  replace({_v("Investors")}, ',', ', ') AS investors, replace({_v("Energy companies")}, ',', ', ') AS energy_companies,
  replace({_v("Current chip types")}, ',', ', ') AS chip_types, {country(_v("Country"))} AS country,
  {_v("Address")} AS address,
  nullif(regexp_extract({_v("Address")}, ',\\s*([A-Z]{{2}})\\s+\\d{{5}}', 1), '') AS state_code
{_from("data_centers/data_centers.csv")}
"""

TIMELINES_SQL = f"""
SELECT {_v("Data center")} AS data_center, {_v("Date", "DATE")} AS seen_on, {_v("Construction status")} AS status,
  {_v("Buildings operational", "DOUBLE")} AS buildings, {_v("IT power (MW)", "DOUBLE")} AS it_power_mw,
  {_v("Power (MW)", "DOUBLE")} AS power_mw, {_v("H100 equivalents", "DOUBLE")} AS h100_equivalents,
  {_v("Total capital cost (2025 USD billions)", "DOUBLE")} AS cost_bn_usd
{_from("data_centers/data_center_timelines.csv")}
QUALIFY row_number() OVER (PARTITION BY data_center, seen_on ORDER BY row_number DESC) = 1
"""

# The sales write "MI300X" and "Rubin" for what the list of chips calls "Instinct MI300X" and "R200".
CHIPS_SQL = f"""
WITH types AS (
  SELECT {_v("Name")} AS chip, {_v("ML Hardware (linked)")} AS hardware, {_v("H100e", "DOUBLE")} AS h100_equivalent
  {_from("data_centers/chip_types.csv")}
)
SELECT {_v("Chip manufacturer")} AS designer, {_v("Chip type")} AS chip, {_v("Start date", "DATE")} AS quarter,
  {_v("End date", "DATE")} AS quarter_end, {_v("Number of Units", "BIGINT")} AS chips,
  {_v("Number of Units (5th percentile)", "BIGINT")} AS chips_low,
  {_v("Number of Units (95th percentile)", "BIGINT")} AS chips_high,
  {_v("Compute estimate in H100e (median)", "DOUBLE")} AS h100_equivalents,
  {_v("H100e (5th percentile)", "DOUBLE")} AS h100_low, {_v("H100e (95th percentile)", "DOUBLE")} AS h100_high,
  nullif({_v("Total TDP (W)", "DOUBLE")}, 0) / 1e6 AS power_mw,
  nullif({_v("Cost Estimate (USD)", "DOUBLE")}, 0) AS cost_usd,
  coalesce({_v("Incomplete")} <> 'True', true) AS is_complete, t.hardware
FROM rows_raw LEFT JOIN types t
  ON t.chip IN ({_v("Chip type")}, 'Instinct ' || {_v("Chip type")}, replace({_v("Chip type")}, 'Rubin', 'R200'))
WHERE file = 'ai_chip_sales/timelines_by_chip.csv'
"""

BENCHMARKS_SQL = f"""
SELECT {_v("benchmark")} AS benchmark, {_v("source_file")} AS file, {_v("release_date", "DATE")} AS released_on,
  {_v("random_baseline", "DOUBLE")} AS score_by_chance, {_v("score_ceiling", "DOUBLE")} AS best_possible_score,
  {_v("superseded_by")} AS replaced_by
{_from(METADATA)} AND {_v("source_file")} IN (
  SELECT replace(file, 'benchmark_data/', '') FROM rows_raw WHERE file NOT LIKE '%/epoch_capabilities_index/%'
)
"""

SCORES_SQL = f"""
WITH known AS (
  SELECT {_v("model_version")} AS model_version, {_v("model_group")} AS model, {_v("display_name")} AS display_name
  {_from("benchmark_data/model_metadata.csv")}
  QUALIFY row_number() OVER (PARTITION BY model_version ORDER BY row_number) = 1
), runs AS (
  SELECT replace(file, 'benchmark_data/', '') AS file, {_v("Model version")} AS model_version,
    coalesce({_v("Best score (across scorers)", "DOUBLE")}, {_v("mean_score", "DOUBLE")}) AS score,
    {_v("stderr", "DOUBLE")} AS standard_error, {_v("Started at", "DATE")} AS tested_on, row_number
  FROM rows_raw WHERE record->>'$."Model version"' IS NOT NULL AND file LIKE 'benchmark_data/%'
)
SELECT b.benchmark, r.model_version, k.model,
  coalesce(k.display_name, r.model_version) AS version,
  nullif(regexp_extract(r.model_version, '_(none|minimal|low|medium|high|xhigh|max|[0-9]+K)$', 1), '') AS effort,
  r.score, r.standard_error, r.tested_on
FROM runs r JOIN ({BENCHMARKS_SQL}) b USING (file) LEFT JOIN known k USING (model_version)
WHERE r.score IS NOT NULL
QUALIFY row_number() OVER (PARTITION BY b.benchmark, r.model_version ORDER BY r.score DESC, r.row_number) = 1
"""

CAPABILITY_SQL = f"""
SELECT {_v("Model")} AS model, {_v("date", "DATE")} AS published_on, {_v("eci", "DOUBLE")} AS capability_index,
  {_v("eci_ci_low", "DOUBLE")} AS index_low, {_v("eci_ci_high", "DOUBLE")} AS index_high
{_from("benchmark_data/epoch_capabilities_index/eci_scores.csv")} AND {_v("eci", "DOUBLE")} IS NOT NULL
"""

COMPANIES_SQL = f"""
SELECT {_v("Name")} AS company, {_v("Founding date", "DATE")} AS founded_on,
  {_v("Total equity funding", "DOUBLE")} AS equity_funding_usd
{_from("ai_companies/ai_companies.csv")}
"""


def _reports(
    file: str, measure: str, value: str, unit: str, detail: str, day: str = "Date", where: str = "true"
) -> str:
    return f"""
SELECT {_v("Company")} AS company, '{measure}' AS measure, {_v(day, "DATE")} AS reported_for, {detail} AS detail,
  {_v(value, "DOUBLE")} AS value, {unit} AS unit, {_v("Confidence")} AS confidence, {_v("Source 1")} AS url
{_from(f"ai_companies/ai_companies_{file}.csv")} AND {where}"""


REPORTS_SQL = f"""
WITH r AS ({
    " UNION ALL ".join(
        [
            _reports("revenue_reports", "yearly_revenue", "Annualized revenue (USD)", "'USD'", _v("Scope")),
            _reports("staff_reports", "staff", "Staff count", "'people'", _v("Type")),
            _reports(
                "usage_reports",
                "active_users",
                "Active users",
                f"'users ' || lower({_v('Active users time period')})",
                _v("Product"),
            ),
            _reports("usage_reports", "tokens_per_day", "Daily tokens", "'tokens'", _v("Product")),
            _reports(
                "funding_rounds",
                "funding",
                "Funding (equity)",
                "'USD'",
                _v("Type"),
                "Close date",
                f"{_v('Status')} = 'Closed'",
            ),
            _reports(
                "funding_rounds",
                "valuation",
                "Valuation (post-money)",
                "'USD'",
                _v("Type"),
                "Close date",
                f"{_v('Status')} = 'Closed'",
            ),
        ]
    )
})
SELECT company, measure, reported_for,
  row_number() OVER (
    PARTITION BY company, measure, reported_for ORDER BY detail NULLS LAST, value DESC, url) AS report_no,
  value, unit, detail, confidence, url
FROM r WHERE value IS NOT NULL AND reported_for IS NOT NULL AND company IS NOT NULL
"""

SILVER_SQL = {
    "models": MODELS_SQL,
    "hardware": HARDWARE_SQL,
    "clusters": CLUSTERS_SQL,
    "data_centers": DATA_CENTERS_SQL,
    "timelines": TIMELINES_SQL,
    "chips": CHIPS_SQL,
    "benchmarks": BENCHMARKS_SQL,
    "scores": SCORES_SQL,
    "capability": CAPABILITY_SQL,
    "companies": COMPANIES_SQL,
    "reports": REPORTS_SQL,
}

# ------------------------------------------------------------------------------------------------ Gold
_CODE = "(SELECT max(cn.country_code) FROM country_names cn WHERE cn.country = {})"

DIM_MODEL_SQL = f"""
WITH m AS (
  SELECT *, (SELECT max(c.country) FROM country_names c WHERE c.theirs = countries[1]) AS country FROM models
)
SELECT m.model, m.published_on, nullif(array_to_string(m.organizations, ', '), '') AS organization,
  m.country, {_CODE.format("m.country")} AS country_code, nullif(m.domains[1], '') AS domain,
  nullif(array_to_string(m.domains, ', '), '') AS all_domains, m.tasks, m.access, m.accessibility, m.code,
  m.parameters, m.active_parameters, c.capability_index,
  rank() OVER (PARTITION BY c.capability_index IS NULL ORDER BY c.capability_index DESC)
    * CASE WHEN c.capability_index IS NOT NULL THEN 1 END AS capability_rank,
  rank() OVER (PARTITION BY m.access, c.capability_index IS NULL ORDER BY c.capability_index DESC)
    * CASE WHEN c.capability_index IS NOT NULL AND m.access <> 'unknown' THEN 1 END AS rank_in_access,
  m.is_notable, m.is_frontier, m.base_model, m.hugging_face_id, m.citations, m.confidence, m.url
FROM m LEFT JOIN capability c USING (model)
"""

ORGANIZATION_SQL = """
WITH o AS (
  SELECT unnest(organizations) AS organization,
    unnest(CASE WHEN len(countries) = len(organizations) THEN countries
      WHEN len(list_distinct(countries)) = 1 THEN list_transform(organizations, lambda x: countries[1])
      ELSE list_transform(organizations, lambda x: NULL) END) AS theirs,
    unnest(CASE WHEN len(sectors) = len(organizations) THEN sectors
      ELSE list_transform(organizations, lambda x: NULL) END) AS sector,
    model, published_on, access, is_notable
  FROM models
), named AS (SELECT o.*, c.country, c.country_code FROM o LEFT JOIN country_names c USING (theirs))
SELECT organization, mode(country) AS country, mode(country_code) AS country_code, mode(sector) AS sector,
  count(DISTINCT model) AS models, count(DISTINCT model) FILTER (access = 'open') AS open_models,
  count(DISTINCT model) FILTER (is_notable) AS notable_models, min(published_on) AS first_model_on,
  max(published_on) AS newest_model_on
FROM named GROUP BY 1
"""

MODEL_ORGANIZATION_SQL = """
SELECT DISTINCT unnest(organizations) AS organization, model, published_on, access, is_notable FROM models
"""

DIM_HARDWARE_SQL = """
SELECT h.*, h.best_ops / nullif(h.power_w, 0) AS ops_per_watt, h.best_ops / nullif(h.price_usd, 0) AS ops_per_usd,
  (SELECT count(*) FROM models m WHERE list_contains(string_split(m.hardware, ','), h.hardware)) AS models_trained
FROM hardware h
"""

DIM_CLUSTER_SQL = f"""
SELECT c.cluster, c.owner, c.users, c.sector, c.certainty, c.country, {_CODE.format("c.country")} AS country_code,
  c.place, c.latitude, c.longitude, c.started_on, h.hardware, c.hardware AS chip_type, c.chips, c.h100_equivalents,
  c.power_mw, c.hardware_cost_usd
FROM clusters c LEFT JOIN hardware h USING (hardware)
"""

DIM_DATA_CENTER_SQL = f"""
WITH now AS (
  SELECT * FROM timelines WHERE seen_on <= $today
  QUALIFY row_number() OVER (PARTITION BY data_center ORDER BY seen_on DESC) = 1
), later AS (
  SELECT data_center, max(power_mw) AS power_mw, max(h100_equivalents) AS h100_equivalents FROM timelines GROUP BY 1
)
SELECT d.data_center, d.owner, nullif(d.owner_certainty, '') AS owner_certainty, d.users, d.project, d.investors,
  d.energy_companies, d.chip_types, d.country, {_CODE.format("d.country")} AS country_code, d.state_code, d.address,
  n.seen_on, n.status, n.buildings, n.it_power_mw, n.power_mw, n.h100_equivalents, n.cost_bn_usd,
  l.power_mw AS planned_power_mw, l.h100_equivalents AS planned_h100_equivalents
FROM data_centers d LEFT JOIN now n USING (data_center) LEFT JOIN later l USING (data_center)
"""

DATA_CENTER_STEP_SQL = """
SELECT data_center, seen_on, status, buildings, it_power_mw, power_mw, h100_equivalents, cost_bn_usd,
  seen_on > $today AS is_planned
FROM timelines
"""

DATA_CENTER_MONTH_SQL = """
WITH months AS (
  SELECT unnest(generate_series(
    (SELECT date_trunc('month', min(seen_on)) FROM timelines),
    (SELECT date_trunc('month', max(seen_on)) FROM timelines), INTERVAL 1 MONTH))::DATE AS month
), states AS (
  SELECT m.month, t.data_center, max_by(t.power_mw, t.seen_on) AS power_mw,
    max_by(t.it_power_mw, t.seen_on) AS it_power_mw,
    max_by(coalesce(t.h100_equivalents, 0), t.seen_on) AS h100_equivalents,
    max_by(t.cost_bn_usd, t.seen_on) AS cost_bn_usd
  FROM months m JOIN timelines t ON t.seen_on <= least(last_day(m.month),
    CASE WHEN m.month <= $today THEN $today::DATE ELSE last_day(m.month) END)
  GROUP BY 1, 2
)
SELECT month, count(*) FILTER (power_mw > 0) AS data_centers, sum(power_mw) AS power_mw,
  sum(it_power_mw) AS it_power_mw, sum(h100_equivalents) AS h100_equivalents, sum(cost_bn_usd) AS cost_bn_usd,
  month > $today AS is_planned
FROM states GROUP BY 1 HAVING sum(power_mw) > 0
"""

CHIP_QUARTER_SQL = """
SELECT chip, quarter, designer, hardware, chips, chips_low, chips_high, h100_equivalents, h100_low, h100_high,
  power_mw, cost_usd, is_complete
FROM chips
"""

DIM_BENCHMARK_SQL = """
SELECT b.benchmark, b.released_on, b.score_by_chance, b.best_possible_score, b.replaced_by, max(s.score) AS best_score,
  max_by(s.model, s.score) AS best_model, count(DISTINCT s.model) AS models
FROM benchmarks b LEFT JOIN scores s USING (benchmark) GROUP BY ALL
"""

SCORE_SQL = """
SELECT s.benchmark, s.model_version, s.model, s.version, s.effort, s.score, s.standard_error, s.tested_on,
  rank() OVER (PARTITION BY s.benchmark ORDER BY s.score DESC) AS rank, m.access
FROM scores s LEFT JOIN models m USING (model)
"""

CAPABILITY_FACT_SQL = """
SELECT c.model, coalesce(c.published_on, m.published_on) AS published_on,
  nullif(array_to_string(m.organizations, ', '), '') AS organization, m.access, c.capability_index, c.index_low,
  c.index_high,
  coalesce(c.capability_index > max(c.capability_index) OVER (ORDER BY c.published_on, c.capability_index
    ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING), true) AS is_record,
  CASE WHEN m.access <> 'unknown' THEN coalesce(c.capability_index > max(c.capability_index) OVER (
    PARTITION BY m.access ORDER BY c.published_on, c.capability_index ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
  ), true) END AS is_record_in_access
FROM capability c JOIN models m USING (model)
"""

FRONTIER_MONTH_SQL = f"""
WITH c AS ({CAPABILITY_FACT_SQL}), months AS (
  SELECT unnest(generate_series((SELECT date_trunc('month', max(first)) FROM (
      SELECT min(published_on) AS first FROM c WHERE access <> 'unknown' GROUP BY access)),
    date_trunc('month', $today::DATE), INTERVAL 1 MONTH))::DATE AS month
), best AS (
  SELECT m.month, c.access, max(c.capability_index) AS capability_index,
    max_by(c.model, c.capability_index) AS model, max_by(c.organization, c.capability_index) AS organization
  FROM months m JOIN c ON c.published_on <= last_day(m.month) AND c.access <> 'unknown' GROUP BY 1, 2
)
SELECT b.month, b.access, b.model, b.organization, b.capability_index,
  CASE WHEN b.access = 'open' THEN round(date_diff('day', (
    SELECT min(c.published_on) FROM c WHERE c.access = 'closed' AND c.capability_index >= b.capability_index
      AND c.published_on <= last_day(b.month)
  ), least(last_day(b.month), $today::DATE)) / 30.44, 1) END AS months_behind_closed,
  last_day(b.month) < $today AS is_complete
FROM best b
"""

TRAINING_SQL = """
SELECT m.model, m.published_on, nullif(array_to_string(m.organizations, ', '), '') AS organization, m.compute_flop,
  m.compute_low_flop, m.compute_high_flop, m.finetune_flop, m.estimation_method, m.dataset_size, m.training_hours,
  h.hardware, m.hardware AS all_hardware, m.chips, m.chip_hours, m.power_w / 1e6 AS power_mw, m.cost_usd, m.confidence
FROM models m LEFT JOIN hardware h ON h.hardware = trim(string_split(m.hardware, ',')[1])
WHERE coalesce(m.compute_flop, m.finetune_flop, m.dataset_size, m.training_hours, m.chips, m.cost_usd) IS NOT NULL
"""

COUNTRY_YEAR_SQL = """
WITH m AS (
  SELECT DISTINCT c.country_code, c.country, year(m.published_on)::INT AS year, m.model, m.access, m.is_notable,
    m.is_frontier, m.compute_flop
  FROM (SELECT *, unnest(list_distinct(countries)) AS theirs FROM models WHERE published_on IS NOT NULL) m
  JOIN country_names c USING (theirs) WHERE c.country_code IS NOT NULL
)
SELECT country_code, year, country, count(*) AS models, count(*) FILTER (access = 'open') AS open_models,
  count(*) FILTER (is_notable) AS notable_models, count(*) FILTER (is_frontier) AS frontier_models,
  max(compute_flop) AS largest_compute_flop, year < year($today::DATE) AS is_complete
FROM m GROUP BY ALL
"""

DIM_COMPANY_SQL = """
SELECT c.company, c.founded_on, c.equity_funding_usd,
  (SELECT max_by(value, reported_for) FROM reports r WHERE r.company = c.company AND measure = 'yearly_revenue'
     AND detail = 'Full company') AS yearly_revenue_usd,
  (SELECT max(reported_for) FROM reports r WHERE r.company = c.company AND measure = 'yearly_revenue'
     AND detail = 'Full company') AS revenue_as_of,
  (SELECT max_by(value, reported_for)::BIGINT FROM reports r WHERE r.company = c.company AND measure = 'staff'
     AND detail = 'Full company') AS staff,
  (SELECT max_by(value, reported_for) FROM reports r WHERE r.company = c.company AND measure = 'valuation')
    AS valuation_usd
FROM companies c
"""

REPORT_SQL = "SELECT * FROM reports"
