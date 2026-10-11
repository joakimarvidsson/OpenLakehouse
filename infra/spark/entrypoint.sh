#!/bin/bash
# Spark container entrypoint (ADR-0018). Renders spark-defaults.conf with the Polaris catalog credentials
# that the api service writes to the spark-secrets volume, then runs either the Spark Connect server
# (default) or any command (spark-submit, pyspark, spark-sql) with the same configuration.
set -euo pipefail
SECRETS=/run/olh-secrets/catalog.env
for _ in $(seq 1 300); do [[ -s "$SECRETS" ]] && break; sleep 1; done
[[ -s "$SECRETS" ]] || { echo "spark: $SECRETS missing (rendered by the api service at start)" >&2; exit 1; }
reader="" writer=""
while IFS='=' read -r key value; do
  case "$key" in
    OLH_SPARK_READER_CREDENTIAL) reader="$value" ;;
    OLH_SPARK_WRITER_CREDENTIAL) writer="$value" ;;
  esac
done < "$SECRETS"
[[ -n "$reader" && -n "$writer" ]] || { echo "spark: incomplete $SECRETS" >&2; exit 1; }

CONF="${SPARK_CONF_DIR:-/tmp/olh-conf}"
umask 077
mkdir -p "$CONF"
sed -e "s|@OLH_CATALOG@|${OLH_CATALOG:-lakehouse}|g" \
    -e "s|@OLH_POLARIS_REALM@|${OLH_POLARIS_REALM:-OPENLAKEHOUSE}|g" \
    -e "s|@OLH_SPARK_DRIVER_MEMORY@|${OLH_SPARK_DRIVER_MEMORY:-1g}|g" \
    /opt/olh/conf/spark-defaults.conf > "$CONF/spark-defaults.conf"
printf 'spark.sql.catalog.lakehouse.credential %s\nspark.sql.catalog.lakehouse_rw.credential %s\n' \
  "$reader" "$writer" >> "$CONF/spark-defaults.conf"
cp /opt/olh/conf/log4j2.properties "$CONF/log4j2.properties"
unset reader writer

case "${1:-connect-server}" in
  connect-server)
    # Spark Connect checks this pre-shared bearer token (env, never the command line). Refuse to run
    # an unauthenticated endpoint: anyone who can reach it can write through lakehouse_rw.
    if [[ -z "${SPARK_CONNECT_AUTHENTICATE_TOKEN:-}" ]]; then
      echo "spark: SPARK_CONNECT_AUTHENTICATE_TOKEN (OLH_SPARK_CONNECT_TOKEN) is not set; refusing to start" >&2
      exit 1
    fi
    exec /opt/spark/bin/spark-submit --class org.apache.spark.sql.connect.service.SparkConnectServer \
      --name openlakehouse-spark-connect ;;
  *)
    unset SPARK_CONNECT_AUTHENTICATE_TOKEN
    exec "$@" ;;
esac
