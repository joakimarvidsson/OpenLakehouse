#!/usr/bin/env bash
# Run the end-to-end + security suites against a running stack (./olh up) from a container
# attached to the platform network. Usage: scripts/test-e2e.sh [pytest args]
# OLH_E2E_PROFILE (default: OLH_PROFILE from the env file, else lite) enables the full-profile suite.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${OLH_ENV_FILE:-$ROOT/.env}"
# shellcheck disable=SC1090
set -a; source "$ENV_FILE"; set +a
SECRET_ARGS=()
if [[ -n "${OLH_BUILD_CA_BUNDLE:-}" ]]; then SECRET_ARGS=(--secret "id=build_ca,src=$OLH_BUILD_CA_BUNDLE"); fi
DOCKER_BUILDKIT=1 docker build -q "${SECRET_ARGS[@]}" --build-arg "API_IMAGE=${OLH_IMAGE_PREFIX:-openlakehouse}/api:${OLH_VERSION:-dev}" \
  -t openlakehouse/e2e:dev -f "$ROOT/tests/Dockerfile" "$ROOT/tests" >/dev/null
mkdir -p "$ROOT/reports"
if [[ $# -eq 0 ]]; then set -- tests/e2e; fi
# Synthetic source fixtures (test-only compose project on the platform network); removed on exit.
export OLH_NETWORK="${OLH_NETWORK:-openlakehouse}"
export OLH_FIXTURES_PROJECT="${OLH_NETWORK}-fixtures"
FIXTURES=(docker compose -f "$ROOT/infra/compose/docker-compose.test.yml")
"${FIXTURES[@]}" up -d --wait --wait-timeout 240 >/dev/null
trap '"${FIXTURES[@]}" down --remove-orphans >/dev/null 2>&1 || true' EXIT
# OLH_TRINO_*/OLH_SPARK_CONNECT_TOKEN let the engine suite (full profile) talk to Trino and Spark Connect
# directly, to prove Polaris enforcement below the API.
# OLH_MLFLOW_S3_SECRET lets the ML suite check that the MLflow storage identity is confined to its prefix.
# OLH_PG_* let the connector suite create a synthetic source database and a least-privilege reader
# role on the platform Postgres; values are passed by name only and never printed.
# The workspace is reached over HTTPS: the suites verify the certificate against the local CA exported by ./olh up
# (ADR-0024). The CA certificate is public; the CA key never leaves the tls-ca volume.
TLS_DIR="$ROOT/.tls/${OLH_PROJECT:-openlakehouse}"
[[ -f "$TLS_DIR/ca.crt" ]] || { echo "missing $TLS_DIR/ca.crt (run ./olh up for this project first)" >&2; exit 1; }
docker run --rm --network "$OLH_NETWORK" \
  -v "$TLS_DIR/ca.crt:/run/olh-tls/ca.crt:ro" \
  -e SSL_CERT_FILE=/run/olh-tls/ca.crt -e OLH_E2E_CA=/run/olh-tls/ca.crt \
  -e OLH_ADMIN_USER -e OLH_ADMIN_PASSWORD -e OLH_POLARIS_ROOT_ID -e OLH_POLARIS_ROOT_SECRET -e OLH_POLARIS_REALM \
  -e OLH_PG_USER -e OLH_PG_PASSWORD -e OLH_MLFLOW_S3_SECRET -e OLH_METRICS_TOKEN -e OLH_ASSISTANT_URL -e OLH_ASSISTANT_OCR_MODEL -e OLH_OIDC_ISSUER -e OLH_OTEL_ENDPOINT -e OLH_SCIM_TOKEN \
  -e OLH_TRINO_RO_PASSWORD -e OLH_TRINO_RW_PASSWORD -e OLH_SPARK_CONNECT_TOKEN \
  -e OLH_E2E_TRINO_VERSION="$(sed -n 's|^ *image: trinodb/trino:||p' "$ROOT/infra/compose/docker-compose.yml")" \
  -e OLH_E2E_PROFILE="${OLH_E2E_PROFILE:-${OLH_PROFILE:-lite}}" \
  -e OLH_E2E_API="${OLH_E2E_API:-https://web:8443/api}" ${OLH_E2E_FINGERPRINT:+-e OLH_E2E_FINGERPRINT=/reports/$(basename "$OLH_E2E_FINGERPRINT")} \
  --user "$(id -u):$(id -g)" -v "$ROOT/tests:/src/tests:ro" -v "$ROOT/reports:/reports" \
  openlakehouse/e2e:dev -v --junitxml="/reports/${OLH_E2E_REPORT:-e2e}-junit.xml" "$@"
