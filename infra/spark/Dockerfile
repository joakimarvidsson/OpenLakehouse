# syntax=docker/dockerfile:1.7
# OpenLakehouse Spark image (full profile, ADR-0018): Apache Spark 4.1.3 (Scala 2.13, Java 21, Python 3)
# + Apache Iceberg 1.12.0 Spark runtime and AWS bundle (S3FileIO). Both Apache-2.0.
# The two jars are downloaded at build time and verified against the SHA-512 published on Maven Central;
# nothing is downloaded at runtime (no spark.jars.packages). Build context: infra/spark.
FROM apache/spark:4.1.3-scala2.13-java21-python3-ubuntu
USER root
# Optional CA bundle for builds behind a TLS-intercepting proxy (OLH_BUILD_CA_BUNDLE); not kept in the image.
RUN --mount=type=secret,id=build_ca,required=false \
    set -eu; \
    if [ -s /run/secrets/build_ca ]; then set -- --cacert /run/secrets/build_ca; else set --; fi; \
    cd /opt/spark/jars; \
    for jar in iceberg-spark-runtime-4.1_2.13/1.12.0/iceberg-spark-runtime-4.1_2.13-1.12.0.jar \
               iceberg-aws-bundle/1.12.0/iceberg-aws-bundle-1.12.0.jar; do \
      # Maven Central rate-limits shared CI addresses (HTTP 429), so fall back to Google's Maven Central mirror; \
      # the SHA-512 check below makes the source irrelevant to what is installed. \
      for base in https://repo1.maven.org/maven2 https://maven-central.storage-download.googleapis.com/maven2; do \
        curl -fsSL "$@" --retry 3 --retry-delay 10 --retry-all-errors -o "$(basename "$jar")" \
          "$base/org/apache/iceberg/$jar" && break; \
      done; \
    done; \
    printf '%s  %s\n' \
      ac1e2cb00970309f0c6bf241fabf334aef373c1f3e3b443181d429d5f2c0903ace47df9cfc1d55c95807a096cf405ae0a8868831b9e9eb5696dfdb6380587f38 \
      iceberg-spark-runtime-4.1_2.13-1.12.0.jar \
      b01456f80142c8837004e31329a0f40db8a9d44917a4a694cb7d8d6d3a68cb20c61e6f7788fa1bdcb95c0edf724322b49667d6f9ef60fc9cc46da5c24ce5c7de \
      iceberg-aws-bundle-1.12.0.jar | sha512sum -c -; \
    chmod 0644 iceberg-*.jar
COPY --chmod=0555 entrypoint.sh /opt/olh/entrypoint.sh
COPY --chmod=0555 spark-defaults.conf log4j2.properties /opt/olh/conf/
COPY --chmod=0555 jobs/*.py /opt/olh/jobs/
LABEL org.opencontainers.image.title="openlakehouse-spark" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.description="Apache Spark 4.1.3 + Apache Iceberg 1.12.0 for the OpenLakehouse full profile"
# Credentials arrive at start from the spark-secrets volume (rendered by the api service).
ENV AWS_REGION=us-east-1 SPARK_CONF_DIR=/tmp/olh-conf
USER 185
WORKDIR /opt/spark/work-dir
EXPOSE 15002
ENTRYPOINT ["/opt/olh/entrypoint.sh"]
CMD ["connect-server"]
