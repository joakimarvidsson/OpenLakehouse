#!/usr/bin/env bash
# Online backup: catalog + control-plane + MLflow databases (pg_dump), then the warehouse bucket (S3 copy,
# including the MLflow artifacts under mlflow/), then the notebook files (notebooks volume, ADR-0019).
# Order matters: Iceberg files are immutable, so objects copied after the dump include every file
# the dumped catalog references. Do not run table maintenance (snapshot expiry) during a backup.
# Output: backups/olh-<UTC timestamp>.tar.gz   (secrets are NOT included — back up .env separately)
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${OLH_ENV_FILE:-$ROOT/.env}"
set -a; source "$ENV_FILE"; set +a
PROJECT="${OLH_PROJECT:-openlakehouse}"
NET="${OLH_NETWORK:-openlakehouse}"
compose() { docker compose -p "$PROJECT" --env-file "$ENV_FILE" -f "$ROOT/infra/compose/docker-compose.yml" "$@"; }

TS="$(date -u +%Y%m%dT%H%M%SZ)"
OUT="$ROOT/backups"; DIR="$OUT/olh-$TS"
mkdir -p "$DIR/db" "$DIR/objects"
echo "[backup] dumping databases"
for db in openlakehouse polaris mlflow; do
  # mlflow (ADR-0022) is absent on deployments that never started the MLflow service.
  if [[ "$db" == mlflow ]] && ! compose exec -T postgres psql -U "${OLH_PG_USER:-olh}" -d openlakehouse -tAc \
      "SELECT 1 FROM pg_database WHERE datname = 'mlflow'" | grep -q 1; then continue; fi
  compose exec -T postgres pg_dump -U "${OLH_PG_USER:-olh}" -Fc "$db" > "$DIR/db/$db.dump"
done
echo "[backup] copying warehouse objects"
docker run --rm --network "$NET" --user "$(id -u):$(id -g)" -v "$DIR/objects:/backup" \
  -e OLH_S3_ROOT_USER -e OLH_S3_ROOT_PASSWORD -e OLH_WAREHOUSE_BUCKET -e OLH_S3_ENDPOINT=http://rustfs:9000 \
  "openlakehouse/api:${OLH_VERSION:-dev}" python -m openlakehouse.ops.objects backup /backup
echo "[backup] copying notebooks"
compose exec -T notebooks tar -C /notebooks -cf - . > "$DIR/notebooks.tar"
cat > "$DIR/backup.json" <<JSON
{"created_at": "$TS", "project": "$PROJECT", "olh_version": "${OLH_VERSION:-dev}",
 "postgres_image": "postgres:17.11-alpine", "polaris_image": "apache/polaris:1.8.0", "rustfs_image": "rustfs/rustfs:1.0.1",
 "polaris_realm": "${OLH_POLARIS_REALM:-OPENLAKEHOUSE}", "bucket": "${OLH_WAREHOUSE_BUCKET:-lakehouse}"}
JSON
tar -C "$OUT" -czf "$OUT/olh-$TS.tar.gz" "olh-$TS"
rm -rf "$DIR"
echo "$OUT/olh-$TS.tar.gz"
