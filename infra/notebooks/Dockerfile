# syntax=docker/dockerfile:1.7
# OpenLakehouse notebook server (ADR-0019): marimo + the platform SDK + data libraries, and the notebook
# agent. Build context: repository root. No platform packages (openlakehouse-api) and no credentials.
FROM python:3.13.18-slim-bookworm AS build
ENV UV_PROJECT_ENVIRONMENT=/opt/venv UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PIP_DISABLE_PIP_VERSION_CHECK=1
# Optional: a CA bundle for builds behind a TLS-intercepting proxy (OLH_BUILD_CA_BUNDLE). Not kept in the image.
RUN --mount=type=secret,id=build_ca,required=false \
    if [ -s /run/secrets/build_ca ]; then cp /run/secrets/build_ca /tmp/ca.crt; fi
ENV SSL_CERT_FILE=/tmp/ca.crt PIP_CERT=/tmp/ca.crt
RUN if [ ! -s /tmp/ca.crt ]; then cp /etc/ssl/certs/ca-certificates.crt /tmp/ca.crt; fi \
 && pip install --no-cache-dir uv==0.11.32
WORKDIR /src
# The lockfile covers the whole workspace, so every member's pyproject.toml must be present; only the SDK
# and the notebooks package are installed.
COPY pyproject.toml uv.lock ./
COPY apps/api/pyproject.toml apps/api/pyproject.toml
COPY domains/markets/pyproject.toml domains/markets/pyproject.toml
COPY packages/sdk-python/pyproject.toml packages/sdk-python/pyproject.toml
COPY packages/connectors/pyproject.toml packages/connectors/pyproject.toml
COPY packages/orchestration-dagster/pyproject.toml packages/orchestration-dagster/pyproject.toml
COPY packages/notebooks/pyproject.toml packages/notebooks/pyproject.toml
COPY packages/ml/pyproject.toml packages/ml/pyproject.toml
COPY packages/sdk-python/src packages/sdk-python/src
COPY packages/notebooks/src packages/notebooks/src
RUN uv sync --frozen --no-dev --package openlakehouse-notebooks --no-editable \
 && /opt/venv/bin/python -c "import marimo, altair, duckdb, pandas, pyarrow, openlakehouse_sdk, openlakehouse_notebooks" \
 && ! /opt/venv/bin/python -c "import openlakehouse" 2>/dev/null

FROM python:3.13.18-slim-bookworm
LABEL org.opencontainers.image.title="openlakehouse-notebooks" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.source="https://github.com/openlakehouse/openlakehouse"
# Security updates of the base distribution (ADR-0037): published base images lag the distribution's fixes.
RUN apt-get update && apt-get upgrade -y --no-install-recommends && rm -rf /var/lib/apt/lists/*
# /notebooks is the notebooks volume (created here so a new named volume inherits the ownership).
RUN groupadd --system --gid 10002 olhnb && useradd --system --uid 10002 --gid olhnb --home /home/olhnb olhnb \
 && mkdir -p /notebooks /home/olhnb && chown olhnb:olhnb /notebooks /home/olhnb && chmod 0770 /notebooks
COPY --from=build /opt/venv /opt/venv
COPY infra/notebooks/marimo.toml /etc/olh-notebooks/marimo/marimo.toml
RUN chmod 0755 /etc/olh-notebooks /etc/olh-notebooks/marimo && chmod 0444 /etc/olh-notebooks/marimo/marimo.toml
ENV PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1 HOME=/home/olhnb XDG_CONFIG_HOME=/etc/olh-notebooks \
    XDG_CACHE_HOME=/tmp/cache OLH_NOTEBOOKS_DIR=/notebooks OLH_URL=http://api:8000
USER 10002:10002
WORKDIR /home/olhnb
EXPOSE 2718 2719
HEALTHCHECK --interval=10s --timeout=5s --retries=10 \
  CMD ["python", "-c", "import urllib.request;urllib.request.urlopen('http://127.0.0.1:2719/health', timeout=4)"]
CMD ["olh-notebooks"]
