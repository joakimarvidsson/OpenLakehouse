# syntax=docker/dockerfile:1.7
# OpenLakehouse API image. Build context: repository root.
FROM python:3.13.18-slim-bookworm AS build
ENV UV_PROJECT_ENVIRONMENT=/opt/venv UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PIP_DISABLE_PIP_VERSION_CHECK=1
# Optional: a CA bundle for builds behind a TLS-intercepting proxy (OLH_BUILD_CA_BUNDLE). Not kept in the image.
RUN --mount=type=secret,id=build_ca,required=false \
    if [ -s /run/secrets/build_ca ]; then cp /run/secrets/build_ca /tmp/ca.crt; fi
ENV SSL_CERT_FILE=/tmp/ca.crt PIP_CERT=/tmp/ca.crt
RUN if [ ! -s /tmp/ca.crt ]; then cp /etc/ssl/certs/ca-certificates.crt /tmp/ca.crt; fi \
 && pip install --no-cache-dir uv==0.11.32
WORKDIR /src
COPY pyproject.toml uv.lock ./
COPY apps/api/pyproject.toml apps/api/pyproject.toml
COPY domains/markets/pyproject.toml domains/markets/pyproject.toml
COPY domains/numerai/pyproject.toml domains/numerai/pyproject.toml
COPY domains/weather/pyproject.toml domains/weather/pyproject.toml
COPY domains/filings/pyproject.toml domains/filings/pyproject.toml
COPY domains/crypto/pyproject.toml domains/crypto/pyproject.toml
COPY domains/positions/pyproject.toml domains/positions/pyproject.toml
COPY domains/commodities/pyproject.toml domains/commodities/pyproject.toml
COPY domains/agriculture/pyproject.toml domains/agriculture/pyproject.toml
COPY domains/yields/pyproject.toml domains/yields/pyproject.toml
COPY domains/debt/pyproject.toml domains/debt/pyproject.toml
COPY domains/europe/pyproject.toml domains/europe/pyproject.toml
COPY domains/electricity/pyproject.toml domains/electricity/pyproject.toml
COPY domains/centralbanks/pyproject.toml domains/centralbanks/pyproject.toml
COPY domains/banks/pyproject.toml domains/banks/pyproject.toml
COPY domains/housing/pyproject.toml domains/housing/pyproject.toml
COPY domains/holdings/pyproject.toml domains/holdings/pyproject.toml
COPY domains/contracts/pyproject.toml domains/contracts/pyproject.toml
COPY domains/complaints/pyproject.toml domains/complaints/pyproject.toml
COPY domains/funding/pyproject.toml domains/funding/pyproject.toml
COPY domains/economies/pyproject.toml domains/economies/pyproject.toml
COPY domains/hazards/pyproject.toml domains/hazards/pyproject.toml
COPY domains/counties/pyproject.toml domains/counties/pyproject.toml
COPY domains/flights/pyproject.toml domains/flights/pyproject.toml
COPY domains/loans/pyproject.toml domains/loans/pyproject.toml
COPY domains/medicare/pyproject.toml domains/medicare/pyproject.toml
COPY domains/elections/pyproject.toml domains/elections/pyproject.toml
COPY domains/roads/pyproject.toml domains/roads/pyproject.toml
COPY domains/climate/pyproject.toml domains/climate/pyproject.toml
COPY domains/businesses/pyproject.toml domains/businesses/pyproject.toml
COPY domains/homes/pyproject.toml domains/homes/pyproject.toml
COPY domains/nonprofits/pyproject.toml domains/nonprofits/pyproject.toml
COPY domains/football/pyproject.toml domains/football/pyproject.toml
COPY domains/conflicts/pyproject.toml domains/conflicts/pyproject.toml
COPY domains/refugees/pyproject.toml domains/refugees/pyproject.toml
COPY domains/medicines/pyproject.toml domains/medicines/pyproject.toml
COPY domains/households/pyproject.toml domains/households/pyproject.toml
COPY domains/planet/pyproject.toml domains/planet/pyproject.toml
COPY domains/population/pyproject.toml domains/population/pyproject.toml
COPY domains/space/pyproject.toml domains/space/pyproject.toml
COPY domains/wealth/pyproject.toml domains/wealth/pyproject.toml
COPY domains/borders/pyproject.toml domains/borders/pyproject.toml
COPY domains/hurricanes/pyproject.toml domains/hurricanes/pyproject.toml
COPY domains/foods/pyproject.toml domains/foods/pyproject.toml
COPY domains/occupations/pyproject.toml domains/occupations/pyproject.toml
COPY domains/air/pyproject.toml domains/air/pyproject.toml
COPY domains/moves/pyproject.toml domains/moves/pyproject.toml
COPY domains/colleges/pyproject.toml domains/colleges/pyproject.toml
COPY domains/places/pyproject.toml domains/places/pyproject.toml
COPY domains/health/pyproject.toml domains/health/pyproject.toml
COPY domains/regulations/pyproject.toml domains/regulations/pyproject.toml
COPY domains/aimodels/pyproject.toml domains/aimodels/pyproject.toml
COPY domains/vulnerabilities/pyproject.toml domains/vulnerabilities/pyproject.toml
COPY domains/emissions/pyproject.toml domains/emissions/pyproject.toml
COPY domains/countries/pyproject.toml domains/countries/pyproject.toml
COPY packages/sdk-python/pyproject.toml packages/sdk-python/pyproject.toml
COPY packages/connectors/pyproject.toml packages/connectors/pyproject.toml
COPY packages/orchestration-dagster/pyproject.toml packages/orchestration-dagster/pyproject.toml
COPY packages/notebooks/pyproject.toml packages/notebooks/pyproject.toml
COPY packages/ml/pyproject.toml packages/ml/pyproject.toml
COPY apps/api/src apps/api/src
COPY domains/markets/src domains/markets/src
COPY domains/numerai/src domains/numerai/src
COPY domains/weather/src domains/weather/src
COPY domains/filings/src domains/filings/src
COPY domains/crypto/src domains/crypto/src
COPY domains/positions/src domains/positions/src
COPY domains/commodities/src domains/commodities/src
COPY domains/agriculture/src domains/agriculture/src
COPY domains/yields/src domains/yields/src
COPY domains/debt/src domains/debt/src
COPY domains/europe/src domains/europe/src
COPY domains/electricity/src domains/electricity/src
COPY domains/centralbanks/src domains/centralbanks/src
COPY domains/banks/src domains/banks/src
COPY domains/housing/src domains/housing/src
COPY domains/holdings/src domains/holdings/src
COPY domains/contracts/src domains/contracts/src
COPY domains/complaints/src domains/complaints/src
COPY domains/funding/src domains/funding/src
COPY domains/economies/src domains/economies/src
COPY domains/hazards/src domains/hazards/src
COPY domains/counties/src domains/counties/src
COPY domains/flights/src domains/flights/src
COPY domains/loans/src domains/loans/src
COPY domains/medicare/src domains/medicare/src
COPY domains/elections/src domains/elections/src
COPY domains/roads/src domains/roads/src
COPY domains/climate/src domains/climate/src
COPY domains/businesses/src domains/businesses/src
COPY domains/homes/src domains/homes/src
COPY domains/nonprofits/src domains/nonprofits/src
COPY domains/football/src domains/football/src
COPY domains/conflicts/src domains/conflicts/src
COPY domains/refugees/src domains/refugees/src
COPY domains/medicines/src domains/medicines/src
COPY domains/households/src domains/households/src
COPY domains/planet/src domains/planet/src
COPY domains/population/src domains/population/src
COPY domains/space/src domains/space/src
COPY domains/wealth/src domains/wealth/src
COPY domains/borders/src domains/borders/src
COPY domains/hurricanes/src domains/hurricanes/src
COPY domains/foods/src domains/foods/src
COPY domains/occupations/src domains/occupations/src
COPY domains/air/src domains/air/src
COPY domains/moves/src domains/moves/src
COPY domains/colleges/src domains/colleges/src
COPY domains/places/src domains/places/src
COPY domains/health/src domains/health/src
COPY domains/regulations/src domains/regulations/src
COPY domains/aimodels/src domains/aimodels/src
COPY domains/vulnerabilities/src domains/vulnerabilities/src
COPY domains/emissions/src domains/emissions/src
COPY domains/countries/src domains/countries/src
COPY packages/sdk-python/src packages/sdk-python/src
COPY packages/connectors/src packages/connectors/src
COPY packages/orchestration-dagster/src packages/orchestration-dagster/src
COPY packages/ml/src packages/ml/src
# Every workspace member except openlakehouse-notebooks (marimo lives only in the notebook image, ADR-0019).
RUN uv sync --frozen --no-dev --no-editable --package openlakehouse-api --package openlakehouse-markets --package openlakehouse-numerai \
      --package openlakehouse-weather \
      --package openlakehouse-filings \
      --package openlakehouse-crypto \
      --package openlakehouse-positions \
      --package openlakehouse-commodities \
      --package openlakehouse-agriculture \
      --package openlakehouse-yields \
      --package openlakehouse-debt \
      --package openlakehouse-europe \
      --package openlakehouse-electricity \
      --package openlakehouse-centralbanks \
      --package openlakehouse-banks \
      --package openlakehouse-housing \
      --package openlakehouse-holdings \
      --package openlakehouse-contracts \
      --package openlakehouse-complaints \
      --package openlakehouse-funding \
      --package openlakehouse-economies \
      --package openlakehouse-hazards \
      --package openlakehouse-counties \
      --package openlakehouse-flights \
      --package openlakehouse-loans \
      --package openlakehouse-medicare \
      --package openlakehouse-elections \
      --package openlakehouse-roads \
      --package openlakehouse-climate \
      --package openlakehouse-businesses \
      --package openlakehouse-homes \
      --package openlakehouse-nonprofits \
      --package openlakehouse-football \
      --package openlakehouse-conflicts \
      --package openlakehouse-refugees \
      --package openlakehouse-medicines \
      --package openlakehouse-households \
      --package openlakehouse-planet \
      --package openlakehouse-population \
      --package openlakehouse-space \
      --package openlakehouse-wealth \
      --package openlakehouse-borders \
      --package openlakehouse-hurricanes \
      --package openlakehouse-foods \
      --package openlakehouse-occupations \
      --package openlakehouse-air \
      --package openlakehouse-moves \
      --package openlakehouse-colleges \
      --package openlakehouse-places \
      --package openlakehouse-health \
      --package openlakehouse-regulations \
      --package openlakehouse-aimodels \
      --package openlakehouse-vulnerabilities \
      --package openlakehouse-emissions \
      --package openlakehouse-countries \
      --package openlakehouse-sdk --package openlakehouse-connectors --package openlakehouse-orchestration-dagster \
      --package openlakehouse-ml \
 && ! /opt/venv/bin/python -c "import marimo" 2>/dev/null
# GPU images (ADR-0040): replace the locked CPU torch with the same version from a CUDA wheel index (pulls NVIDIA's
# CUDA runtime wheels, several GB). Empty by default: the published images are CPU builds.
ARG OLH_TORCH_INDEX=
RUN if [ -n "$OLH_TORCH_INDEX" ]; then       v="$(/opt/venv/bin/python -c 'import torch; print(torch.__version__.split("+")[0])')";       uv pip install --python /opt/venv/bin/python --index-url "$OLH_TORCH_INDEX" --extra-index-url https://pypi.org/simple         --index-strategy unsafe-best-match --reinstall-package torch "torch==$v"       && /opt/venv/bin/python -c "import torch; assert torch.version.cuda, 'not a CUDA build'; print('torch', torch.__version__)";     fi
# Bake DuckDB extensions so the runtime never downloads code.
RUN mkdir -p /opt/duckdb/extensions && /opt/venv/bin/python -c "\
import duckdb; c = duckdb.connect(config={'extension_directory': '/opt/duckdb/extensions'}); \
[c.execute(f'INSTALL {e}') for e in ('httpfs', 'avro', 'iceberg')]; \
[c.execute(f'LOAD {e}') for e in ('httpfs', 'avro', 'iceberg')]"

# pg_dump 17 for platform backups (ADR-0024). The control-plane database is PostgreSQL 17, and pg_dump refuses
# servers newer than itself, so the client comes from the same pinned PostgreSQL image, with the shared libraries it
# needs beyond the glibc base (identical in this bookworm base). Runs as /opt/pg17/bin/pg_dump with LD_LIBRARY_PATH.
FROM postgres:17.12-bookworm AS pgclient
RUN set -eux; mkdir -p /out/bin /out/lib; cp /usr/lib/postgresql/17/bin/pg_dump /out/bin/pg_dump; \
    ldd /usr/lib/postgresql/17/bin/pg_dump | awk '/=>/ {print $3}' | while read -r lib; do \
      case "$(basename "$lib")" in libc.so.*|libm.so.*|libresolv.so.*|libdl.so.*|libpthread.so.*|librt.so.*|libutil.so.*) ;; \
        *) cp -L "$lib" /out/lib/ ;; esac; done

FROM python:3.13.18-slim-bookworm
LABEL org.opencontainers.image.title="openlakehouse-api" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.source="https://github.com/openlakehouse/openlakehouse"
# /var/lib/openlakehouse/dagster is DAGSTER_HOME for the full profile's Dagster services (same image).
# /run/olh-engines/{trino,spark}: mount points of the engine-secret volumes the API renders (full profile,
# ADR-0018); created here so new volumes inherit olh ownership.
# /var/lib/openlakehouse/backups: platform backup archives (ADR-0024), a dedicated volume written by the api service
# (platform_backup runs in the control plane in every profile).
# libgomp1: OpenMP runtime of LightGBM/XGBoost/CatBoost (ADR-0022, CPU builds).
# Also applies the distribution's security updates (ADR-0037): published base images lag them.
RUN apt-get update && apt-get upgrade -y --no-install-recommends \
 && apt-get install -y --no-install-recommends libgomp1=12.2.0-14+deb12u1 \
 && rm -rf /var/lib/apt/lists/*
RUN groupadd --system --gid 10001 olh && useradd --system --uid 10001 --gid olh --home /var/lib/openlakehouse olh \
 && mkdir -p /var/lib/openlakehouse/dagster /var/lib/openlakehouse/backups /run/olh-engines/trino /run/olh-engines/spark \
 && chown -R olh:olh /var/lib/openlakehouse /run/olh-engines
COPY --from=build /opt/venv /opt/venv
COPY --from=build --chmod=0555 /opt/duckdb /opt/duckdb
COPY --from=pgclient --chmod=0555 /out /opt/pg17
ENV PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1 OLH_DATA_DIR=/var/lib/openlakehouse \
    RUNTIME__DLTHUB_TELEMETRY=false RUNTIME__LOG_LEVEL=WARNING
USER 10001:10001
WORKDIR /var/lib/openlakehouse
EXPOSE 8000
CMD ["openlakehouse-api", "serve", "--port", "8000"]
# Commit the image was built from, recorded on trained models (ADR-0022). Last, so it never busts the cache.
ARG OLH_GIT_SHA=unknown
ENV OLH_GIT_SHA=${OLH_GIT_SHA} MLFLOW_DISABLE_TELEMETRY=true MLFLOW_DISABLE_AGENT_HINT=1
