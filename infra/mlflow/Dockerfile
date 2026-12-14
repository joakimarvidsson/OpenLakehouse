# syntax=docker/dockerfile:1.7
# MLflow tracking server + model registry (ADR-0022). Build context: infra/mlflow.
# Every Python dependency is pinned with hashes in requirements.txt (compiled from requirements.in).
FROM python:3.13.18-slim-bookworm AS build
ENV PIP_DISABLE_PIP_VERSION_CHECK=1
COPY requirements.txt /tmp/requirements.txt
# Optional: a CA bundle for builds behind a TLS-intercepting proxy (OLH_BUILD_CA_BUNDLE). Not kept in the image.
RUN --mount=type=secret,id=build_ca,required=false \
    if [ -s /run/secrets/build_ca ]; then export PIP_CERT=/run/secrets/build_ca; fi; \
    python -m venv /opt/venv \
 && /opt/venv/bin/pip install --no-cache-dir --require-hashes --only-binary=:all: -r /tmp/requirements.txt \
 && /opt/venv/bin/python -c "import mlflow, psycopg, boto3; print(mlflow.__version__)"

FROM python:3.13.18-slim-bookworm
LABEL org.opencontainers.image.title="openlakehouse-mlflow" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.source="https://github.com/openlakehouse/openlakehouse"
# Security updates of the base distribution (ADR-0037): published base images lag the distribution's fixes.
RUN apt-get update && apt-get upgrade -y --no-install-recommends && rm -rf /var/lib/apt/lists/*
RUN groupadd --system --gid 10003 mlflow && useradd --system --uid 10003 --gid mlflow --home /home/mlflow mlflow \
 && mkdir -p /home/mlflow && chown mlflow:mlflow /home/mlflow
COPY --from=build /opt/venv /opt/venv
COPY --chmod=0555 entrypoint.sh /usr/local/bin/olh-mlflow
# MLFLOW_SERVER_ENABLE_JOB_EXECUTION=false: no huey job runner (it serves GenAI scorers and prompt optimisation,
# unused here) - it spawns extra processes and pushed the server past its 1 GB limit at start-up.
ENV PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1 HOME=/home/mlflow \
    MLFLOW_DISABLE_TELEMETRY=true DO_NOT_TRACK=true MLFLOW_DISABLE_AGENT_HINT=1 \
    MLFLOW_STATIC_PREFIX=/mlflow MLFLOW_SERVER_ENABLE_JOB_EXECUTION=false
USER 10003:10003
WORKDIR /home/mlflow
EXPOSE 5000
HEALTHCHECK --interval=10s --timeout=5s --retries=10 \
  CMD ["python", "-c", "import urllib.request;urllib.request.urlopen('http://127.0.0.1:5000/mlflow/health', timeout=4)"]
ENTRYPOINT ["olh-mlflow"]
