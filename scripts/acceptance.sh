#!/usr/bin/env bash
# Full acceptance run from scratch in an isolated compose project ("olh-acc" by default):
#   unit tests → fresh deploy (new secrets) → e2e + security → browser → restart → persistence check
#   → backup → isolated restore ("olh-acc-restore") → persistence check on the restored stack
#   → the catalog's database is lost and rebuilt from the storage → persistence check again.
# Only the olh-acc* projects are created/destroyed; your main deployment is untouched.
# OLH_ACC_UNIT_TESTS=0 leaves out the unit tests, for CI, where the job before this one ran them.
# OLH_ACC_PROFILE=full deploys the full profile (Dagster executor + Marquez, ADR-0017) and runs the
# full-profile e2e suites too (Dagster/Marquez, Trino/Spark engines) and a spark-submit job; the default
# stays lite. The isolated restore check always uses lite.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
export OLH_PROJECT="${OLH_ACC_PROJECT:-olh-acc}" OLH_NETWORK="${OLH_ACC_PROJECT:-olh-acc}"
export OLH_ENV_FILE="$ROOT/.env.$OLH_PROJECT"
OFFSET="${OLH_ACC_PORT_OFFSET:-200}"
ACC_PROFILE="${OLH_ACC_PROFILE:-lite}"
case "$ACC_PROFILE" in lite|full) ;; *) echo "OLH_ACC_PROFILE must be lite or full" >&2; exit 2 ;; esac
export OLH_PROFILE="$ACC_PROFILE" OLH_E2E_PROFILE="$ACC_PROFILE"
RESTORE="$OLH_PROJECT-restore"
REPORTS="$ROOT/reports"; mkdir -p "$REPORTS"
FP="$REPORTS/acceptance-fingerprint.json"; rm -f "$FP"
log() { printf '\n=== [acceptance] %s ===\n' "$*"; }
cleanup() {
  if [[ "${OLH_ACC_KEEP:-0}" != "1" ]]; then
    docker compose -p "$RESTORE" -f infra/compose/docker-compose.yml --env-file "$ROOT/.env.$RESTORE" down -v >/dev/null 2>&1 || true
    ./olh compose down -v >/dev/null 2>&1 || true
    rm -f "$OLH_ENV_FILE" "$ROOT/.env.$RESTORE"
    rm -rf "$ROOT/.tls/$OLH_PROJECT" "$ROOT/.tls/$RESTORE"
  fi
}
trap cleanup EXIT

# In CI another job of the same run has passed these on the same commit, and this one waits for it.
if [[ "${OLH_ACC_UNIT_TESTS:-1}" != "0" ]]; then
  log "unit tests"
  uv run pytest apps domains packages -q -n auto --dist loadfile
fi

log "fresh deploy ($OLH_PROJECT, profile $ACC_PROFILE)"
cleanup
OLH_BUILD_CA_BUNDLE="${OLH_BUILD_CA_BUNDLE:-$(grep -s '^OLH_BUILD_CA_BUNDLE=' .env | cut -d= -f2 || true)}" ./olh init >/dev/null
cat >> "$OLH_ENV_FILE" <<ENV
OLH_WEB_PORT=$((8080 + OFFSET))
OLH_WEB_TLS_PORT=$((8444 + OFFSET))
OLH_API_PORT=$((8000 + OFFSET))
OLH_POLARIS_PORT=$((8181 + OFFSET))
OLH_S3_PORT=$((9000 + OFFSET))
OLH_S3_CONSOLE_PORT=$((9001 + OFFSET))
OLH_DAGSTER_PORT=$((3000 + OFFSET))
OLH_MARQUEZ_PORT=$((5000 + OFFSET))
OLH_MARQUEZ_WEB_PORT=$((3001 + OFFSET))
OLH_TRINO_PORT=$((8443 + OFFSET))
OLH_NOTEBOOK_PORT=$((8082 + OFFSET))
OLH_MLFLOW_PORT=$((8083 + OFFSET))
# Test deployment: table maintenance may delete orphan files older than 10 s (default floor 1 hour, ADR-0021),
# so the e2e suite can plant an orphan and see it removed without waiting an hour.
OLH_ENVIRONMENT=test
OLH_MAINTENANCE_ORPHAN_MIN_AGE_S=10
# Workspace assistant (ADR-0030) against the scripted model fixture that scripts/test-e2e.sh starts.
OLH_ASSISTANT_URL=http://olh-fake-model:8000/v1
OLH_ASSISTANT_MODEL=fake-model
OLH_ASSISTANT_OCR_MODEL=fake-ocr
# Weather (ADR-0115), exchange rates (ADR-0116) and company filings (ADR-0117): real data that was recorded once, so that the suite
# does not depend on these services being up. Numerai (ADR-0119) and Hyperliquid (ADR-0118) do not allow copies, so their rows are written by hand.
OLH_WEATHER_URL=http://synthetic-api:8000/noaa
OLH_RATES_URL=http://synthetic-api:8000/ecb
OLH_NUMERAI_URL=http://synthetic-api:8000/numerai
OLH_CFTC_URL=http://synthetic-api:8000/cftc
OLH_COMMODITIES_URL=http://synthetic-api:8000/worldbank
OLH_WORLD_BANK_URL=http://synthetic-api:8000/wdi
OLH_TREASURY_URL=http://synthetic-api:8000/treasury
OLH_EURO_YIELDS_URL=http://synthetic-api:8000/ecb-yields
OLH_DEBT_URL=http://synthetic-api:8000/debt
OLH_TREASURY_DIRECT_URL=http://synthetic-api:8000/treasurydirect
OLH_EUROSTAT_URL=http://synthetic-api:8000/eurostat
OLH_ELECTRICITY_URL=http://synthetic-api:8000/ember
OLH_BIS_URL=http://synthetic-api:8000/bis
OLH_FDIC_URL=http://synthetic-api:8000/fdic
OLH_FHFA_URL=http://synthetic-api:8000/fhfa
OLH_TIC_URL=http://synthetic-api:8000/tic
OLH_COMPLAINTS_URL=http://synthetic-api:8000/cfpb
OLH_FUNDING_URL=http://synthetic-api:8000/ofr
OLH_MARKET_STRESS_URL=http://synthetic-api:8000/ofr/fsi.csv
OLH_ECONOMIES_URL=http://synthetic-api:8000/oecd
OLH_STORMS_URL=http://synthetic-api:8000/noaa
OLH_EARTHQUAKES_URL=http://synthetic-api:8000/usgs
OLH_BEA_URL=http://synthetic-api:8000/bea
OLH_FLIGHTS_URL=http://synthetic-api:8000/bts
OLH_LOANS_URL=http://synthetic-api:8000/sba
OLH_MEDICARE_URL=http://synthetic-api:8000/cms
OLH_ELECTIONS_URL=http://synthetic-api:8000/fec
OLH_ROADS_URL=http://synthetic-api:8000/nhtsa
OLH_CLIMATE_URL=http://synthetic-api:8000/climdiv
OLH_BUSINESS_URL=http://synthetic-api:8000/cbp
OLH_HOMES_URL=http://synthetic-api:8000/bps
OLH_NONPROFITS_URL=http://synthetic-api:8000/irs-eo
OLH_FOOTBALL_URL=http://synthetic-api:8000/football
OLH_CONFLICTS_URL=http://synthetic-api:8000/ucdp
OLH_REFUGEES_URL=http://synthetic-api:8000/unhcr
OLH_MEDICAID_URL=http://synthetic-api:8000/nadac
OLH_MEDICAID_FILES_URL=http://synthetic-api:8000/nadac
OLH_HOUSEHOLDS_URL=http://synthetic-api:8000/acs
OLH_GLOBAL_TEMPERATURE_URL=http://synthetic-api:8000/planet/temperature
OLH_GASES_URL=http://synthetic-api:8000/planet/gases
OLH_SEA_ICE_URL=http://synthetic-api:8000/planet/ice
OLH_SEA_LEVEL_URL=http://synthetic-api:8000/planet/sea_level
OLH_POPULATION_URL=http://synthetic-api:8000/unpop
OLH_SPACE_URL=http://synthetic-api:8000/space
OLH_EXOPLANETS_URL=http://synthetic-api:8000/space/TAP/sync
OLH_WEALTH_URL=http://synthetic-api:8000/dfa.zip
OLH_BORDERS_URL=http://synthetic-api:8000/borders.csv
OLH_HURRICANES_URL=http://synthetic-api:8000/nhc/hurdat
OLH_HURRICANES_RECENT_URL=http://synthetic-api:8000/nhc/btk
OLH_FOODS_URL=http://synthetic-api:8000/download-datasets
OLH_OCCUPATIONS_URL=http://synthetic-api:8000/occupations/database.html
OLH_OCCUPATIONS_AI_URL=http://synthetic-api:8000/occupations
OLH_MORTGAGES_URL=http://synthetic-api:8000/hmda
OLH_AIR_URL=http://synthetic-api:8000/airdata
OLH_MOVES_URL=http://synthetic-api:8000/irs-soi
OLH_COLLEGES_URL=http://synthetic-api:8000/scorecard/
OLH_CDC_URL=http://synthetic-api:8000/cdc
OLH_FEDERAL_REGISTER_URL=http://synthetic-api:8000/federalregister
OLH_EPOCH_URL=http://synthetic-api:8000/epoch
OLH_NVD_URL=http://synthetic-api:8000/flaws/nvd
OLH_KEV_URL=http://synthetic-api:8000/flaws/kev.json
OLH_EPSS_URL=http://synthetic-api:8000/flaws/epss.csv.gz
OLH_CWE_URL=http://synthetic-api:8000/flaws/cwe.zip
# No weights of TabICL there: the tests do not depend on Hugging Face (ADR-0178).
OLH_TABICL_WEIGHTS_URL=http://synthetic-api:8000/no-weights
OLH_AIRPORTS_URL=http://synthetic-api:8000/ourairports
OLH_CENSUS_URL=http://synthetic-api:8000/census
OLH_FHFA_COUNTIES_URL=http://synthetic-api:8000/fhfa-counties
OLH_EMISSIONS_URL=http://synthetic-api:8000/owid
OLH_USASPENDING_URL=http://synthetic-api:8000/usaspending
OLH_USDA_PSD_URL=http://synthetic-api:8000/usda/psd_alldata_csv.zip
OLH_HYPERLIQUID_URL=http://synthetic-api:8000/hyperliquid
OLH_SEC_URL=http://synthetic-api:8000/sec
OLH_SEC_FILES_URL=http://synthetic-api:8000/sec-site
OLH_SEC_CONTACT="Acceptance run test@example.com"
# MCP write tools (ADR-0052): agents may request changes that the user approves; tested by tests/e2e/test_13_mcp.py.
OLH_MCP_WRITE_TOOLS=true
# Single sign-on (ADR-0032) against the Keycloak test realm that scripts/test-e2e.sh starts (fixture credentials).
OLH_OIDC_ISSUER=http://olh-keycloak:8080/realms/openlakehouse
OLH_OIDC_CLIENT_ID=openlakehouse-workspace
OLH_OIDC_CLIENT_SECRET=olh-e2e-client-secret-not-for-production
OLH_OIDC_REDIRECT_URL=https://web:8443/api/auth/oidc/callback
# SCIM provisioning (ADR-0039): a per-run bearer token the e2e suite plays the identity provider with.
OLH_SCIM_TOKEN=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
# Tracing (ADR-0038) into the Jaeger fixture that scripts/test-e2e.sh starts; spans sent before it is up are dropped.
OLH_OTEL_ENDPOINT=http://olh-jaeger:4318
OLH_POLARIS_OTEL_DISABLED=false
OLH_POLARIS_OTEL_ENDPOINT=http://olh-jaeger:4317
ENV
./olh up
log "deployed profile: $ACC_PROFILE"
./olh status

log "end-to-end + security"
OLH_E2E_REPORT=acc-e2e scripts/test-e2e.sh

if [[ "$ACC_PROFILE" == "full" ]]; then
  log "spark batch job runner (spark-submit in a one-off container)"
  ./olh spark-submit /opt/olh/jobs/engine_check.py | tee "$REPORTS/acc-spark-submit.log"
  grep -Eq '^OLH_ENGINE_CHECK table=lakehouse.gld_markets.fct_daily_features rows=[1-9][0-9]* ' "$REPORTS/acc-spark-submit.log"
fi

log "browser"
set -a; source "$OLH_ENV_FILE"; set +a
# The scripted assistant model (ADR-0030) for the SQL editor's Ask panel, and the recorded rates for the
# pipeline runs; removed right after.
FAKE_MODEL=(docker compose -p "$OLH_NETWORK-fixtures" -f infra/compose/docker-compose.test.yml)
"${FAKE_MODEL[@]}" up -d --wait --wait-timeout 120 fake-model synthetic-api >/dev/null
OLH_UI_URL="https://127.0.0.1:$OLH_WEB_TLS_PORT" OLH_UI_CA="$ROOT/.tls/$OLH_PROJECT/ca.crt" \
  uv run pytest tests/browser -v --junitxml="$REPORTS/acc-browser-junit.xml"
"${FAKE_MODEL[@]}" down --remove-orphans >/dev/null 2>&1 || true

log "record data fingerprint"
OLH_E2E_FINGERPRINT="$FP" OLH_E2E_REPORT=acc-fingerprint scripts/test-e2e.sh tests/e2e/test_03_persistence.py
test -s "$FP"

log "restart and verify persistence"
./olh down
./olh up
OLH_E2E_FINGERPRINT="$FP" OLH_E2E_REPORT=acc-restart scripts/test-e2e.sh tests/e2e/test_03_persistence.py

log "backup"
ARCHIVE="$(scripts/backup.sh | tail -1)"
echo "archive: $ARCHIVE"
# The source stack is not needed any more: stopping it frees the runner's memory for the restored stack and its
# fixtures (the full profile plus a second stack and Keycloak exceeded it) and proves the restore stands alone.
./olh down

log "restore into isolated project ($RESTORE)"
scripts/restore.sh "$ARCHIVE" --name "$RESTORE" --port-offset $((OFFSET + 100))
OLH_ENV_FILE="$ROOT/.env.$RESTORE" OLH_NETWORK="$RESTORE" OLH_PROJECT="$RESTORE" OLH_E2E_FINGERPRINT="$FP" \
  OLH_E2E_REPORT=acc-restore scripts/test-e2e.sh tests/e2e/test_03_persistence.py
rm -f "$ARCHIVE"

log "lose the database of the catalog and rebuild it from the storage (docs/runbook.md, ADR-0182)"
(
  set -a; source "$ROOT/.env.$RESTORE"; set +a
  export OLH_ENV_FILE="$ROOT/.env.$RESTORE"
  rc() { docker compose -p "$RESTORE" --env-file "$OLH_ENV_FILE" -f infra/compose/docker-compose.yml "$@"; }
  rc stop api polaris
  rc exec -T postgres psql -v ON_ERROR_STOP=1 -U "${OLH_PG_USER:-olh}" -d postgres \
    -c 'ALTER DATABASE polaris RENAME TO polaris_damaged' -c 'CREATE DATABASE polaris'
  rc exec -T postgres psql -v ON_ERROR_STOP=1 -U "${OLH_PG_USER:-olh}" -d polaris -c 'CREATE SCHEMA polaris_schema'
  rc run --rm -T polaris-bootstrap
  rc up -d --wait --no-build
  rc exec -T api openlakehouse-api rebuild-catalog | tee "$REPORTS/acc-rebuild-dry.log"
  grep -q 'MISSING    gld_markets.fct_daily_features ' "$REPORTS/acc-rebuild-dry.log"
  rc exec -T api openlakehouse-api rebuild-catalog --apply | tee "$REPORTS/acc-rebuild.log"
  grep -q 'REGISTERED gld_markets.fct_daily_features ' "$REPORTS/acc-rebuild.log"
  rc restart api
  rc up -d --wait --no-build
)
OLH_ENV_FILE="$ROOT/.env.$RESTORE" OLH_NETWORK="$RESTORE" OLH_PROJECT="$RESTORE" OLH_E2E_FINGERPRINT="$FP" \
  OLH_E2E_REPORT=acc-rebuild scripts/test-e2e.sh tests/e2e/test_03_persistence.py
log "ALL ACCEPTANCE STEPS PASSED (profile $ACC_PROFILE)"
