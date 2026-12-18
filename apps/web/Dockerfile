# syntax=docker/dockerfile:1

# ---- build ----
# The bundle is plain JavaScript and CSS, the same for every platform, so it is built on the build host's own
# platform: no Node under emulation for multi-platform builds (ADR-0041), only the nginx stage is per-platform.
FROM --platform=$BUILDPLATFORM node:22.24.0-alpine3.24 AS build
WORKDIR /app
COPY package.json package-lock.json ./
# Optional build secret `build_ca` (extra CA bundle) for builds behind a TLS-intercepting proxy:
#   docker build --secret id=build_ca,src=/path/ca.crt ...
RUN --mount=type=secret,id=build_ca,required=false \
    if [ -s /run/secrets/build_ca ]; then export NODE_EXTRA_CA_CERTS=/run/secrets/build_ca; fi; \
    npm ci --no-audit --no-fund
COPY . .
RUN npm run build

# ---- runtime ----
# Debian trixie rather than Alpine (ADR-0050): Alpine's arm64 builds can lag its security fixes by days, which
# blocked a release; Debian ships fixes for both architectures together.
FROM nginxinc/nginx-unprivileged:1.31.7-trixie
# Upstream for /api/ (compose service name by default); override at runtime if needed.
# OLH_NOTEBOOK_SERVER_TOKEN is set by compose; empty here, so the notebook origin fails closed.
ENV OLH_API_UPSTREAM=http://api:8000 \
    OLH_NOTEBOOKS_UPSTREAM=http://notebooks:2718 \
    OLH_NOTEBOOK_SERVER_TOKEN="" \
    OLH_MLFLOW_UPSTREAM=http://mlflow:5000 \
    NGINX_ENTRYPOINT_LOCAL_RESOLVERS=1 \
    OLH_WEB_TLS_PORT=8443
USER root
# Security updates of the base distribution (ADR-0037): published base images lag the distribution's fixes.
RUN --mount=type=secret,id=build_ca,required=false \
    if [ -s /run/secrets/build_ca ]; then cp /run/secrets/build_ca /usr/local/share/ca-certificates/build-ca.crt \
      && update-ca-certificates >/dev/null; fi; \
    apt-get update && apt-get upgrade -y --no-install-recommends && rm -rf /var/lib/apt/lists/* \
    && rm -f /usr/local/share/ca-certificates/build-ca.crt && update-ca-certificates --fresh >/dev/null \
    && rm -f /etc/nginx/conf.d/default.conf && mkdir -p /etc/nginx/snippets
COPY nginx/security-headers.conf /etc/nginx/snippets/security-headers.conf
COPY nginx/notebook-headers.conf /etc/nginx/snippets/notebook-headers.conf
COPY nginx/mlflow-headers.conf /etc/nginx/snippets/mlflow-headers.conf
COPY nginx/api-headers.conf /etc/nginx/snippets/api-headers.conf
COPY nginx/tls.conf /etc/nginx/snippets/tls.conf
COPY nginx/default.conf.template /etc/nginx/templates/default.conf.template
COPY --from=build /app/dist /usr/share/nginx/html
RUN chown -R 101:101 /etc/nginx/conf.d && chmod -R a+rX /usr/share/nginx/html /etc/nginx/snippets /etc/nginx/templates
USER 101
# /etc/nginx/tls: server certificate and key from the tls-data volume (read-only mount, written by tls-init).
EXPOSE 8080 8443 8081 8083
HEALTHCHECK --interval=10s --timeout=3s --retries=5 CMD curl -fsS -o /dev/null http://127.0.0.1:8080/healthz || exit 1
