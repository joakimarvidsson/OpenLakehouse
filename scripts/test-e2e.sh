#!/usr/bin/env bash
# Run the end-to-end + security suites against a running stack (./olh up) from a container
# attached to the platform network. Usage: scripts/test-e2e.sh [pytest args]
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${OLH_ENV_FILE:-$ROOT/.env}"
# shellcheck disable=SC1090
set -a; source "$ENV_FILE"; set +a
SECRET_ARGS=()
if [[ -n "${OLH_BUILD_CA_BUNDLE:-}" ]]; then SECRET_ARGS=(--secret "id=build_ca,src=$OLH_BUILD_CA_BUNDLE"); fi
DOCKER_BUILDKIT=1 docker build -q "${SECRET_ARGS[@]}" --build-arg "API_IMAGE=openlakehouse/api:${OLH_VERSION:-dev}" \
  -t openlakehouse/e2e:dev -f "$ROOT/tests/Dockerfile" "$ROOT/tests" >/dev/null
mkdir -p "$ROOT/reports"
if [[ $# -eq 0 ]]; then set -- tests/e2e; fi
docker run --rm --network "${OLH_NETWORK:-openlakehouse}" \
  -e OLH_ADMIN_USER -e OLH_ADMIN_PASSWORD -e OLH_POLARIS_ROOT_ID -e OLH_POLARIS_ROOT_SECRET -e OLH_POLARIS_REALM \
  -e OLH_E2E_API="${OLH_E2E_API:-http://web:8080/api}" ${OLH_E2E_FINGERPRINT:+-e OLH_E2E_FINGERPRINT=/reports/$(basename "$OLH_E2E_FINGERPRINT")} \
  --user "$(id -u):$(id -g)" -v "$ROOT/tests:/src/tests:ro" -v "$ROOT/reports:/reports" \
  openlakehouse/e2e:dev -v --junitxml="/reports/${OLH_E2E_REPORT:-e2e}-junit.xml" "$@"
