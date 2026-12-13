#!/usr/bin/env bash
# Restore a backup archive into an ISOLATED deployment (separate compose project, network, volumes
# and ports), leaving the running platform untouched.
#
#   scripts/restore.sh backups/olh-<ts>.tar.gz [--name olh-restore] [--port-offset 100]
#
# The restored deployment uses the same secrets file (.env, or OLH_ENV_FILE), because catalog
# principal secrets are encrypted with OLH_JWT_SECRET and Polaris' root credentials live in the dump.
# Tear it down with:  docker compose -p <name> -f infra/compose/docker-compose.yml down -v
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ARCHIVE="${1:?usage: restore.sh <archive.tar.gz> [--name N] [--port-offset N]}"; shift
NAME="olh-restore"; OFFSET=100
while [[ $# -gt 0 ]]; do
  case "$1" in
    --name) NAME="$2"; shift 2 ;;
    --port-offset) OFFSET="$2"; shift 2 ;;
    *) echo "unknown option $1" >&2; exit 2 ;;
  esac
done
[[ "$NAME" =~ ^[a-z0-9][a-z0-9-]*$ ]] || { echo "invalid --name" >&2; exit 2; }
BASE_ENV="${OLH_ENV_FILE:-$ROOT/.env}"
WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT
chmod 700 "$WORK"
if [[ "$ARCHIVE" == *.enc ]]; then
  # Encrypted archive (ADR-0024): decrypt with OLH_BACKUP_KEY inside the API image; the key goes through the
  # environment (by name), never the command line.
  OLH_BACKUP_KEY="$(sed -n 's/^OLH_BACKUP_KEY=//p' "$BASE_ENV" | tail -1)"
  [[ -n "$OLH_BACKUP_KEY" ]] || { echo "OLH_BACKUP_KEY is missing from $BASE_ENV: cannot decrypt the archive" >&2; exit 1; }
  export OLH_BACKUP_KEY
  cp "$ARCHIVE" "$WORK/archive.enc"
  echo "[restore] decrypting archive"
  docker run --rm --user "$(id -u):$(id -g)" -e OLH_BACKUP_KEY -v "$WORK:/w" \
    "${OLH_IMAGE_PREFIX:-openlakehouse}/api:${OLH_VERSION:-dev}" python -m openlakehouse.backup decrypt /w/archive.enc /w/archive.tar.gz
  rm -f "$WORK/archive.enc"
  ARCHIVE="$WORK/archive.tar.gz"
fi
tar -C "$WORK" -xzf "$ARCHIVE"
SRC="$(find "$WORK" -mindepth 1 -maxdepth 1 -type d | head -1)"

ENV_FILE="$ROOT/.env.$NAME"
umask 077
grep -vE '^(OLH_(WEB|WEB_TLS|API|POLARIS|S3|S3_CONSOLE|NOTEBOOK|MLFLOW)_PORT|OLH_NETWORK)=' "$BASE_ENV" > "$ENV_FILE"
cat >> "$ENV_FILE" <<ENV
OLH_NETWORK=$NAME
OLH_WEB_PORT=$((8080 + OFFSET))
OLH_WEB_TLS_PORT=$((8444 + OFFSET))
OLH_API_PORT=$((8000 + OFFSET))
OLH_POLARIS_PORT=$((8181 + OFFSET))
OLH_S3_PORT=$((9000 + OFFSET))
OLH_S3_CONSOLE_PORT=$((9001 + OFFSET))
OLH_NOTEBOOK_PORT=$((8082 + OFFSET))
OLH_MLFLOW_PORT=$((8083 + OFFSET))
ENV
set -a; source "$ENV_FILE"; set +a
export OLH_ENV_FILE="$ENV_FILE"
compose() { docker compose -p "$NAME" --env-file "$ENV_FILE" -f "$ROOT/infra/compose/docker-compose.yml" "$@"; }

echo "[restore] starting storage and database for '$NAME'"
compose up -d --wait postgres rustfs
for db in openlakehouse polaris mlflow; do
  [[ -f "$SRC/db/$db.dump" ]] || continue
  echo "[restore] restoring database $db"
  compose exec -T postgres pg_restore -U "${OLH_PG_USER:-olh}" -d "$db" --clean --if-exists --no-owner \
    < "$SRC/db/$db.dump"
done
echo "[restore] restoring warehouse objects"
docker run --rm --network "$NAME" --user "$(id -u):$(id -g)" -v "$SRC/objects:/backup:ro" \
  -e OLH_S3_ROOT_USER -e OLH_S3_ROOT_PASSWORD -e OLH_WAREHOUSE_BUCKET -e OLH_S3_ENDPOINT=http://rustfs:9000 \
  "${OLH_IMAGE_PREFIX:-openlakehouse}/api:${OLH_VERSION:-dev}" python -m openlakehouse.ops.objects restore /backup
if [[ -f "$SRC/notebooks.tar" ]]; then
  echo "[restore] restoring notebooks"
  compose run --rm --no-deps -T notebooks tar -C /notebooks -xzf - < "$SRC/notebooks.tar"
fi
echo "[restore] starting the platform"
compose up -d --wait --no-build
# The restored stack has its own local CA (tls-init on a new volume): export it for this project's clients.
TLS_DIR="$ROOT/.tls/$NAME"; mkdir -p "$TLS_DIR"
compose run --rm --no-deps -T --entrypoint cat tls-init /tls/ca.crt > "$TLS_DIR/ca.crt"
echo "[restore] done. Web UI: https://${OLH_BIND:-127.0.0.1}:$OLH_WEB_TLS_PORT (CA: $TLS_DIR/ca.crt)"
