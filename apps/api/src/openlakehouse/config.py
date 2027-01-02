"""Runtime configuration, read from environment variables (prefix ``OLH_``)."""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ORPHAN_MIN_AGE_FLOOR_S = 3600
PROD = "prod"
ENV_RE = re.compile(r"^[a-z][a-z0-9]{0,15}$")
_TABLE_IDENT = re.compile(r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$")


def scoped_ident(environment: str, name: str) -> str:
    """The lineage/quality/maintenance name of a table in an environment (ADR-0034).

    Prod tables keep their plain ``ns.table`` name; tables in other environments are recorded as
    ``<env>:ns.table`` so dev/test runs never mix with prod lineage. Non-table names (``models:/…``,
    source URIs) are left unchanged."""
    if environment == PROD or not _TABLE_IDENT.match(name):
        return name
    return f"{environment}:{name}"


class Settings(BaseSettings):
    # Without hide_input_in_errors, a wrong or missing setting prints all others, passwords included, into the log.
    model_config = SettingsConfigDict(env_prefix="OLH_", extra="ignore", hide_input_in_errors=True)

    version: str = "dev"
    environment: str = Field("dev", description="dev | test | prod; isolates catalog + bucket prefixes")

    database_url: str = "postgresql+psycopg://olh:olh@localhost:5432/openlakehouse"
    data_dir: Path = Path("/var/lib/openlakehouse")

    # Auth
    jwt_secret: SecretStr
    jwt_ttl_seconds: int = 8 * 3600
    admin_user: str = "admin"
    admin_password: SecretStr | None = None

    # Lakehouse
    polaris_url: str = "http://polaris:8181"
    polaris_mgmt_url: str = "http://polaris:8182"
    polaris_realm: str = "OPENLAKEHOUSE"
    polaris_root_id: str
    polaris_root_secret: SecretStr
    catalog: str = "lakehouse"
    # Extra catalog environments next to prod (ADR-0034): each is its own Polaris catalog ``<catalog>_<env>``.
    catalog_environments: str = "dev,test"
    # Per-user Polaris principals for interactive catalog access (ADR-0035); off = shared service principals.
    catalog_user_principals: bool = True
    warehouse_bucket: str = "lakehouse"
    s3_endpoint: str = "http://rustfs:9000"
    s3_region: str = "us-east-1"
    s3_root_user: str
    s3_root_password: SecretStr

    # Execution backend (ADR-0017). "inprocess" (lite) runs pipelines on the API's thread pool;
    # "dagster" (full profile) launches them as Dagster runs. The control plane stays the run of record.
    executor: Literal["inprocess", "dagster"] = "inprocess"
    dagster_url: str | None = Field(None, description="Dagster webserver base URL (GraphQL at /graphql)")
    dagster_public_url: str | None = Field(None, description="Dagster UI URL for links shown to users")
    dagster_location: str = "openlakehouse"
    dagster_timeout_s: float = 10.0

    # Lineage export (ADR-0012): every stored OpenLineage event is also POSTed here when set.
    openlineage_url: str | None = Field(None, description="e.g. http://marquez:5000/api/v1/lineage")
    openlineage_timeout_s: float = 5.0
    marquez_url: str | None = Field(None, description="Marquez API base URL (reachability + links)")
    marquez_public_url: str | None = None

    # Additional engines (full profile, ADR-0018). Trino is used by the SQL service when configured;
    # the API renders the engines' catalog credentials into ``engine_secrets_dir/<engine>/``.
    trino_url: str | None = Field(None, description="Trino coordinator, e.g. https://trino:8443")
    trino_ro_password: SecretStr | None = Field(None, description="Password of the Trino user olh_ro")
    trino_rw_password: SecretStr | None = Field(None, description="Password of the Trino user olh_rw")
    spark_connect_url: str | None = Field(None, description="Spark Connect endpoint, e.g. sc://spark:15002")
    spark_connect_token: SecretStr | None = Field(
        None, description="Spark Connect bearer token (table maintenance uses Spark's rewrite_data_files)"
    )
    engine_secrets_dir: Path = Path("/run/olh-engines")

    # Notebooks (ADR-0019). The agent in the notebook container stores/runs notebooks; users open the marimo
    # editor through the web container's notebook origin (``/notebooks/`` on its own port).
    notebooks_agent_url: str | None = Field(None, description="Notebook agent, e.g. http://notebooks:2719")
    notebooks_public_url: str | None = Field(
        None, description="Base URL of the notebook origin as seen by browsers (default: same host, port below)"
    )
    notebooks_public_port: int = 8082
    notebook_token_ttl_s: int = 4 * 3600
    notebook_run_timeout_s: int = 300
    notebook_cookie_secure: bool = False

    # MLflow (ADR-0022): tracking server + model registry on the internal `ml` network. Pipelines and the API
    # use it directly; browsers reach its UI only through the web container's ML origin (``/mlflow/`` on its
    # own port) behind nginx auth_request with an HttpOnly ``olh_ml`` cookie.
    mlflow_tracking_uri: str | None = Field(None, description="e.g. http://mlflow:5000/mlflow")
    mlflow_public_url: str | None = Field(None, description="Base URL of the ML origin as seen by browsers")
    mlflow_public_port: int = 8083
    mlflow_token_ttl_s: int = 4 * 3600
    mlflow_timeout_s: float = 10.0
    # Least-privilege RustFS identity of the MLflow server (artifacts under s3://<bucket>/<prefix>/ only); the
    # API creates/updates it at start-up with the root S3 credentials. Empty secret: not managed here.
    mlflow_s3_user: str = "olh-mlflow"
    mlflow_s3_secret: SecretStr | None = None
    mlflow_artifact_prefix: str = "mlflow"

    # Numerai (ADR-0023): tournament submissions are refused unless this is on. Even when on, this release has no
    # upload client, so the flag only changes the refusal reason. Off by default; never enable it in tests.
    numerai_submissions_enabled: bool = Field(False, description="Allow Numerai submission attempts (default off)")
    # Where numerai_medallion asks for the tournament data (ADR-0119). It sends the names of files and nothing else.
    numerai_url: str = "https://api-tournament.numer.ai"

    # Weather (ADR-0115): where the daily measurements come from. Another address serves the same format, for example a
    # mirror inside a closed network.
    weather_url: str = "https://www.ncei.noaa.gov/access/services/data/v1"
    # The European Central Bank's exchange rates (ADR-0116), or a mirror of them.
    rates_url: str = "https://data-api.ecb.europa.eu/service/data/EXR"
    # Complaints about banks and lenders, from the Consumer Financial Protection Bureau (ADR-0156), or a mirror of them.
    complaints_url: str = "https://www.consumerfinance.gov/data-research/consumer-complaints/search/api/v1/"
    # Large economies and forecasts of the OECD (ADR-0159), or a mirror of its service.
    economies_url: str = "https://sdmx.oecd.org/public/rest"
    # US counties (ADR-0162), or mirrors: the BEA's tables, the Census Bureau's lists of people, the FHFA's prices.
    bea_url: str = "https://apps.bea.gov/regional/zip"
    census_url: str = "https://www2.census.gov/programs-surveys/popest/datasets"
    fhfa_counties_url: str = "https://www.fhfa.gov/hpi/download/annual"
    # Money in US election campaigns (ADR-0176), or a mirror with the same paths.
    elections_url: str = "https://www.fec.gov"
    # Deadly crashes on US roads and vehicle recalls (ADR-0181), or a mirror with the same paths.
    roads_url: str = "https://static.nhtsa.gov"
    # Monthly climate of US counties and states since 1895 (ADR-0207), or a mirror with the same files.
    climate_url: str = "https://www.ncei.noaa.gov/monitoring-content/data/us/climdiv/monthly/current"
    # Businesses, jobs and wages by county and industry (ADR-0210), or a mirror with the same folders.
    business_url: str = "https://www2.census.gov/programs-surveys/cbp"
    # Building permits of new homes by county and state (ADR-0211), or a mirror with the same folders.
    homes_url: str = "https://www2.census.gov/econ/bps"
    # The list of tax-exempt organizations of the IRS (ADR-0212), or a mirror with the same four files.
    nonprofits_url: str = "https://www.irs.gov/pub/irs-soi"
    # Results of international football matches (ADR-0213), or a mirror with the same three files.
    football_url: str = "https://raw.githubusercontent.com/martj42/international_results/master"
    # Events of war and organized violence (ADR-0215), or a mirror with the page of downloads and its files.
    conflicts_url: str = "https://ucdp.uu.se/downloads"
    # Refugees and asylum (ADR-0217), or a mirror that answers with the same zip files.
    refugees_url: str = "https://api.unhcr.org/population/v1"
    # What medicines cost US pharmacies (ADR-0228): the catalogue, and the files that it names, or mirrors.
    medicaid_url: str = "https://data.medicaid.gov"
    medicaid_files_url: str = "https://download.medicaid.gov"
    # The American Community Survey (ADR-0232), or a mirror with the same folders.
    households_url: str = "https://www2.census.gov/programs-surveys/acs/summary_file"
    # How the planet changes (ADR-0238), or mirrors with the same folders.
    global_temperature_url: str = "https://www.ncei.noaa.gov/data/noaa-global-surface-temperature"
    gases_url: str = "https://gml.noaa.gov/webdata/ccgg/trends"
    sea_ice_url: str = "https://noaadata.apps.nsidc.org/NOAA/G02135"
    sea_level_url: str = "https://www.star.nesdis.noaa.gov/socd/lsa/SeaLevelRise/slr"
    # GCAT, the catalogue of launches and objects in space (ADR-0241), or a mirror with the same files
    space_url: str = "https://planet4589.org/space/gcat/tsv"
    # The table service (TAP) of the NASA Exoplanet Archive (ADR-0262), or a mirror that answers the same question
    exoplanets_url: str = "https://exoplanetarchive.ipac.caltech.edu/TAP/sync"
    # Distributional Financial Accounts of the Federal Reserve (ADR-0244), or a mirror with the same archive
    wealth_url: str = "https://www.federalreserve.gov/releases/z1/dataviz/download/zips/dfa.zip"
    # People, cars and trucks that enter the USA by land (ADR-0247), or a mirror
    borders_url: str = "https://data.bts.gov/resource/keg4-3bc2.csv"
    # Records of the National Hurricane Center (ADR-0248), or mirrors with the same files: past seasons, and this one
    hurricanes_url: str = "https://www.nhc.noaa.gov/data/hurdat"
    hurricanes_recent_url: str = "https://ftp.nhc.noaa.gov/atcf/btk"
    # Page with links to the archives of FoodData Central (ADR-0250), or a mirror with the same names
    foods_url: str = "https://fdc.nal.usda.gov/download-datasets"
    # Page with a link to the archive of O*NET, and the site with the Anthropic Economic Index (ADR-0253), or mirrors
    occupations_url: str = "https://www.onetcenter.org/database.html"
    occupations_ai_url: str = "https://huggingface.co"
    # Service that counts the mortgages reported under the Home Mortgage Disclosure Act (ADR-0257), or a mirror
    mortgages_url: str = "https://ffiec.cfpb.gov/v2/data-browser-api/view"
    # World Population Prospects of the UN (ADR-0240), or a mirror with the same files
    population_url: str = "https://population.un.org/wpp/assets/Excel%20Files/1_Indicator%20(Standard)/CSV_FILES"
    # Air quality by US county and day, and measuring stations (ADR-0184), or a mirror with the same files.
    air_url: str = "https://aqs.epa.gov/aqsweb/airdata"
    # Who moves where in the USA, and incomes by county, from tax returns (ADR-0186), or a mirror with the same files.
    moves_url: str = "https://www.irs.gov/pub/irs-soi"
    # Colleges of the USA: the page that links to the raw data of the College Scorecard (ADR-0187), or a mirror.
    colleges_url: str = "https://collegescorecard.ed.gov/data/"
    # Health data of the USA: the open data site of the CDC (ADR-0189), or a mirror of its data sets.
    cdc_url: str = "https://data.cdc.gov"
    # Rules and executive orders of the US government: the interface of the Federal Register (ADR-0193), or a mirror.
    federal_register_url: str = "https://www.federalregister.gov/api/v1"
    # AI models, chips and data centers (ADR-0194), CC BY 4.0, no key.
    epoch_url: str = "https://epoch.ai/data"
    # Security flaws, which are used in attacks, how likely that is, and kinds of mistakes (ADR-0204), or mirrors.
    nvd_url: str = "https://nvd.nist.gov/feeds/json/cve/2.0"
    kev_url: str = "https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json"
    epss_url: str = "https://epss.empiricalsecurity.com/epss_scores-current.csv.gz"
    cwe_url: str = "https://cwe.mitre.org/data/xml/cwec_latest.xml.zip"
    # What Medicare and Medicaid spend in the USA (ADR-0175), or a mirror with the same paths.
    medicare_url: str = "https://data.cms.gov"
    # US small business loans (ADR-0172), or a mirror with the same paths.
    loans_url: str = "https://data.sba.gov"
    # US flights (ADR-0171), or mirrors: the files of the Bureau of Transportation Statistics, the list of OurAirports.
    flights_url: str = "https://transtats.bts.gov"
    airports_url: str = "https://davidmegginson.github.io/ourairports-data"
    # Emissions of countries (ADR-0163), or a mirror of the folder.
    emissions_url: str = "https://owid-public.owid.io/data/co2"
    # Storms in the USA and earthquakes worldwide (ADR-0161), or mirrors of the folder of files and of the service.
    storms_url: str = "https://www.ncei.noaa.gov/pub/data/swdi/stormevents/csvfiles"
    earthquakes_url: str = "https://earthquake.usgs.gov/fdsnws/event/1"
    # Hedge funds, repo and money market funds, from the US Office of Financial Research (ADR-0158), or a mirror.
    funding_url: str = "https://data.financialresearch.gov"
    # File with the OFR Financial Stress Index (ADR-0259), or a mirror
    market_stress_url: str = "https://www.financialresearch.gov/financial-stress-index/data/fsi.csv"
    # Company filings of the US Securities and Exchange Commission (ADR-0117), or a mirror of them. The SEC wants
    # programs to say who runs them, so each installation gives its own name and e-mail address. Only these two
    # addresses get it. The second one has its files of trading activity and fund holdings (ADR-0154).
    sec_url: str = "https://data.sec.gov"
    sec_files_url: str = "https://www.sec.gov"
    sec_contact: str | None = Field(None, description="Name and e-mail address that the SEC may write to")
    # Public market data of the exchange Hyperliquid (ADR-0118). Only this read-only address is ever called.
    hyperliquid_url: str = "https://api.hyperliquid.xyz/info"
    # Commitments of Traders of the US Commodity Futures Trading Commission (ADR-0120).
    cftc_url: str = "https://publicreporting.cftc.gov/resource/6dca-aqww.csv"
    # The World Bank's page that links to the workbook of commodity prices (ADR-0121), or a workbook at a mirror.
    commodities_url: str = "https://www.worldbank.org/en/research/commodity-markets"
    # Countries and their yearly figures from the World Bank (ADR-0125).
    world_bank_url: str = "https://api.worldbank.org/v2"
    # What the US government owes, from the US Treasury (ADR-0127). The pipeline adds the name of each table.
    debt_url: str = "https://api.fiscaldata.treasury.gov/services/api/fiscal_service"
    # The newest auctions of US debt (ADR-0147).
    treasury_direct_url: str = "https://www.treasurydirect.gov/TA_WS"
    # Monthly figures of European economies from Eurostat (ADR-0132). The pipeline adds the name of each table.
    eurostat_url: str = "https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data"
    # Electricity of every country by source from Ember (ADR-0135). The pipeline adds the names of the two files.
    electricity_url: str = "https://files.ember-energy.org/public-downloads/generation/outputs"
    # Policy rates, consumer prices and house prices of the Bank for International Settlements (ADR-0137), three files.
    bis_url: str = "https://data.bis.org/static/bulk"
    # Banks of the United States, their quarters and failures, from the FDIC (ADR-0140). The pipeline adds the table.
    fdic_url: str = "https://api.fdic.gov/banks"
    # House prices of the Federal Housing Finance Agency (ADR-0143), one file.
    fhfa_url: str = "https://www.fhfa.gov/hpi/download/monthly"
    # Foreign holders of American securities (ADR-0146): three files of the Treasury International Capital system.
    tic_url: str = "https://ticdata.treasury.gov/resource-center/data-chart-center/tic/Documents"
    # Contracts of the US government (ADR-0153): the public API of USAspending.gov.
    usaspending_url: str = "https://api.usaspending.gov/api/v2"
    # Yield curves of the euro area from the ECB (ADR-0126). The pipeline adds the series and the days.
    euro_yields_url: str = "https://data-api.ecb.europa.eu/service/data/YC"
    # Daily interest rates of the US Treasury (ADR-0123). The pipeline adds the year and the kind of rate.
    treasury_url: str = (
        "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv"
    )
    # Farm goods by country and year of the US Department of Agriculture (ADR-0122), one zipped file.
    usda_psd_url: str = "https://apps.fas.usda.gov/psdonline/downloads/psd_alldata_csv.zip"

    # The published weights of TabICL, an open foundation model for tables (ADR-0177): fetched from this folder, or a
    # mirror of it, the first time they are needed, into tabicl_weights_dir (default
    # <data_dir>/weights). Checksums are fixed.
    tabicl_weights_url: str = "https://huggingface.co/jingang/TabICL/resolve/4dcd344ece2c00be9e831fdd35bed57b5ad83e19"
    tabicl_weights_dir: Path | None = None

    # Platform backups (ADR-0024): archives are encrypted with OLH_BACKUP_KEY (32 random bytes, urlsafe base64),
    # written to backup_dir (default <data_dir>/backups, a dedicated volume) and the newest backup_retention kept.
    backup_key: SecretStr | None = Field(None, description="Backup encryption key (never backed up with the archives)")
    backup_dir: Path | None = None
    backup_retention: int = Field(7, ge=1, le=365)
    # Dashboards (ADR-0020): cached widget results expire after this many seconds unless a dashboard sets its own TTL.
    dashboard_cache_ttl_s: int = 3600
    dashboard_max_rows: int = 5000

    # Table maintenance (ADR-0021). Orphan files younger than this are never deleted, whatever a run asks for.
    # The floor is 1 hour; lower values are honoured only with OLH_ENVIRONMENT=test (acceptance runs).
    maintenance_orphan_min_age_s: int = 3600
    maintenance_compaction_max_rows: int = 20_000_000

    # MCP server (ADR-0025): read-only tools for AI assistants at /api/mcp, authenticated with platform tokens.
    mcp_enabled: bool = True
    # Extra browser origins allowed to call /api/mcp (comma-separated); same-origin requests are always allowed.
    mcp_allowed_origins: str = ""
    # OAuth 2.1 for MCP clients (ADR-0051): the workspace is the authorization server for /api/mcp, so desktop and
    # IDE agents connect with the user's own sign-in instead of a pasted token.
    mcp_oauth_enabled: bool = True
    # The workspace URL as browsers and MCP clients see it (e.g. https://lakehouse.example.com). It is the OAuth
    # issuer and the base of the MCP resource URL. Unset: taken from each request (scheme + Host).
    public_url: str | None = None
    mcp_oauth_access_ttl_s: int = 3600
    mcp_oauth_refresh_ttl_days: int = 30
    # Hosts whose Client ID Metadata Documents are accepted (comma-separated; "example.com" also covers
    # sub-domains). Empty: any public HTTPS host. Registered (DCR) clients are not affected.
    mcp_oauth_client_hosts: str = ""
    # Fetch client metadata documents from private, loopback and link-local addresses (tests, air-gapped sites).
    mcp_oauth_allow_private_clients: bool = False
    # Dynamic Client Registration (RFC 7591), kept for clients without metadata documents (deprecated in MCP).
    mcp_oauth_registration_enabled: bool = True
    # MCP write tools (ADR-0052): agents may *request* changes (start a pipeline, update table docs); each request
    # waits until the person who connected the agent approves it in the workspace. Off unless an admin opts in.
    mcp_write_tools: bool = False
    mcp_request_ttl_hours: int = 24

    # Single sign-on (ADR-0032): OpenID Connect authorization-code flow with PKCE, confidential client. Off unless
    # oidc_issuer is set. oidc_discovery_url lets the API reach the provider on an internal address (for example
    # http://keycloak:8080/realms/x) while browsers and the token's `iss` use the public issuer URL.
    oidc_issuer: str | None = None
    oidc_discovery_url: str | None = None
    oidc_client_id: str | None = None
    oidc_client_secret: SecretStr | None = None
    oidc_redirect_url: str | None = Field(None, description="https://<workspace>/api/auth/oidc/callback")
    oidc_scopes: str = "openid profile email"
    oidc_username_claim: str = "preferred_username"
    oidc_role_claim: str = "groups"
    # "<claim value>=<role>" pairs, comma separated; the highest matching role wins.
    oidc_role_map: str = "olh-admins=admin,olh-engineers=engineer,olh-analysts=analyst,olh-viewers=viewer"
    # Role for users who match no mapping; empty refuses them.
    oidc_default_role: str = ""
    oidc_display_name: str = "single sign-on"
    # SCIM 2.0 provisioning (ADR-0039): the identity provider pushes users and groups to /api/scim/v2 with this
    # bearer token. Off (404) unless set.
    scim_token: SecretStr | None = None

    # Workspace assistant (ADR-0030): natural language -> SQL with a model behind an OpenAI-compatible
    # chat-completions endpoint (Ollama by default). Off unless assistant_url is set. Only the question and the
    # schemas of readable tables are sent to the model, never table rows.
    assistant_url: str | None = Field(None, description="e.g. http://ollama:11434/v1")
    assistant_model: str = "inkling-2-mini:26b-a5b"
    # Embedding model on the same local endpoint, for semantic catalog search (ADR-0049). Empty: words find the tables.
    assistant_embedding_model: str = "qwen3-embedding:0.6b"
    # Vision model that reads scanned pages of documents (ADR-0101), on the same local endpoint. Empty: off.
    assistant_ocr_model: str = ""
    assistant_api_key: SecretStr | None = None
    assistant_timeout_s: float = 120.0
    assistant_max_tables: int = Field(8, ge=1, le=40)
    # Sent to the local endpoint as `reasoning_effort` (ADR-0044). Thinking models on CPU take minutes per answer
    # with reasoning on; "none" keeps answers to seconds. Use low/medium/high on a GPU. Empty: not sent.
    assistant_reasoning_effort: Literal["", "none", "low", "medium", "high"] = "none"
    # Free-first fallback (ADR-0044): cloud providers tried in this order after the local endpoint, each only when
    # its API key is set (they receive the same question and schemas as the local model). See llm.CLOUD_PRESETS.
    assistant_fallbacks: str = ""
    # The workspace agent (ADR-0045) can read query results. Those rows go only to the local model unless this is
    # set: a cloud fallback then receives them too.
    assistant_cloud_rows: bool = False
    # Explain failed runs that were not started by hand, with the local model only (ADR-0071).
    assistant_explain_failures: bool = True
    assistant_agent_max_steps: int = Field(16, ge=1, le=20)
    assistant_openrouter_api_key: SecretStr | None = None
    assistant_openrouter_model: str | None = None
    assistant_cerebras_api_key: SecretStr | None = None
    assistant_cerebras_model: str | None = None
    assistant_groq_api_key: SecretStr | None = None
    assistant_groq_model: str | None = None
    assistant_huggingface_api_key: SecretStr | None = None
    assistant_huggingface_model: str | None = None

    def cloud_api_key(self, name: str) -> str | None:
        v = getattr(self, f"assistant_{name}_api_key", None)
        return v.get_secret_value() if v else None

    def cloud_model(self, name: str) -> str | None:
        return getattr(self, f"assistant_{name}_model", None)

    # Tracing (ADR-0038): OpenTelemetry spans over OTLP/HTTP, off unless otel_endpoint is set (e.g. the opt-in Jaeger
    # of `./olh tracing enable`: http://jaeger:4318). Spans carry ids, routes and counts, never SQL text or rows.
    otel_endpoint: str | None = Field(None, description="OTLP/HTTP base URL, e.g. http://jaeger:4318")
    otel_service_name: str = "openlakehouse-api"
    otel_sample_ratio: float = Field(1.0, ge=0.0, le=1.0)

    # Limits
    max_concurrent_runs: int = 2
    scheduler_enabled: bool = True
    scheduler_tick_s: float = 5.0
    # How often table-change triggers poll the catalog for new snapshots (ADR-0027).
    sensor_interval_s: float = 30.0
    # Bearer token Prometheus uses for GET /api/metrics (ADR-0028); admins can also read metrics.
    metrics_token: SecretStr | None = None
    query_timeout_s: int = 300
    max_result_rows: int = 10_000
    export_max_rows: int = 5_000_000
    landing_max_bytes: int = 200 * 1024 * 1024  # matches the web proxy client_max_body_size
    connector_max_download_bytes: int = 1024 * 1024 * 1024

    @property
    def warehouse_location(self) -> str:
        return f"s3://{self.warehouse_bucket}/warehouse/{self.catalog}"

    @property
    def environments(self) -> list[str]:
        """Catalog environments, ``prod`` first (ADR-0034). ``prod`` is the main catalog."""
        extra = [e.strip() for e in self.catalog_environments.split(",") if e.strip()]
        for e in extra:
            if not ENV_RE.fullmatch(e) or e == PROD:
                raise ValueError(f"invalid catalog environment {e!r} (lowercase letters/digits, not 'prod')")
        return [PROD, *dict.fromkeys(extra)]

    def catalog_for(self, environment: str = "prod") -> str:
        """The Polaris catalog (warehouse) name of an environment."""
        if environment not in self.environments:
            raise ValueError(f"unknown environment {environment!r}; configured: {', '.join(self.environments)}")
        return self.catalog if environment == PROD else f"{self.catalog}_{environment}"

    def warehouse_location_for(self, environment: str = "prod") -> str:
        return f"s3://{self.warehouse_bucket}/warehouse/{self.catalog_for(environment)}"

    @property
    def orphan_min_age_s(self) -> int:
        """Effective safety floor for orphan-file cleanup (never below 1 hour outside test deployments)."""
        floor = self.maintenance_orphan_min_age_s
        if self.environment != "test":
            floor = max(floor, ORPHAN_MIN_AGE_FLOOR_S)
        return max(floor, 1)

    @property
    def duckdb_extension_dir(self) -> Path | None:
        p = Path("/opt/duckdb/extensions")
        return p if p.exists() else None


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
