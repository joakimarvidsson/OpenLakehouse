#!/bin/bash
# Trino container entrypoint (ADR-0018): wait for the catalog credentials the api service renders into
# the trino-secrets volume, export them for ${ENV:...} substitution in the catalog files, start Trino.
# Nothing secret is baked into the image or passed on a command line.
set -euo pipefail
SECRETS=/etc/trino/olh-secrets
for _ in $(seq 1 300); do
  [[ -s "$SECRETS/catalog.env" && -s "$SECRETS/password.db" && -s "$SECRETS/tls.pem" ]] && break
  sleep 1
done
if [[ ! -s "$SECRETS/catalog.env" || ! -s "$SECRETS/password.db" || ! -s "$SECRETS/tls.pem" ]]; then
  echo "trino: $SECRETS/{catalog.env,password.db,tls.pem} missing (rendered by the api service at start)" >&2
  exit 1
fi
while IFS='=' read -r key value; do
  case "$key" in
    OLH_TRINO_READER_CREDENTIAL|OLH_TRINO_WRITER_CREDENTIAL|OLH_TRINO_SHARED_SECRET) export "$key=$value" ;;
  esac
done < "$SECRETS/catalog.env"
export HOSTNAME="${HOSTNAME:-trino}"  # node.id reads it
exec /usr/lib/trino/bin/launcher run --etc-dir /etc/trino
