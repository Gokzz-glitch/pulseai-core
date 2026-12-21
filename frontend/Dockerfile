# PULSEAI dashboard image: build stage (Node) + unprivileged nginx runtime.
#
# NOT built or run in the authoring environment (no Docker daemon there). The build-stage
# commands were run directly with Node (see docs/ops/deployment.md for what was checked).
#
# Base image pins (exact tags; pin by digest for releases, see backend/Dockerfile):
#   docker buildx imagetools inspect node:22-alpine3.22
#   docker buildx imagetools inspect nginxinc/nginx-unprivileged:1.28-alpine
# Docker Hub's API reported these digests on 2026-12-21 (NOT re-checked against the registry):
#   node:22-alpine3.22                        sha256:cd7807368cf24826297cbad5dca1a44972ccfd770647db52a8c7589eb4599ac8
#   nginxinc/nginx-unprivileged:1.28-alpine   sha256:7377697a821c131a924a7105fafbe7414db4e9fcc77a6f08f776f33f141ec3f8
# Node 22 is used because Vite 8 needs Node >= 20.19 or >= 22.12 and Node 20 is past end of life.

FROM node:22-alpine3.22 AS build
WORKDIR /app

# --ignore-scripts: dependency lifecycle scripts do not run during the build (supply-chain
# hardening); the bundler's native parts ship as prebuilt optional packages.
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund --ignore-scripts

COPY . .

# Vite bakes VITE_* into the bundle: every browser that loads the dashboard can read it, so
# NOTHING secret may ever be passed here. Only the API origin is a build argument. With the
# bundled nginx proxy the API is on the dashboard's own origin, so this is the public URL of
# the dashboard (e.g. https://pulseai.example.org), not a separate API port.
ARG VITE_BACKEND_URL=http://localhost:8080
ENV VITE_BACKEND_URL=$VITE_BACKEND_URL
RUN npm run build

# ---------------------------------------------------------------------------------------
FROM nginxinc/nginx-unprivileged:1.28-alpine AS runtime

ARG VERSION=dev
ARG REVISION=unknown
ARG BUILD_DATE=unknown

LABEL org.opencontainers.image.title="pulseai-frontend" \
      org.opencontainers.image.description="PULSEAI dashboard (static bundle behind unprivileged nginx)" \
      org.opencontainers.image.source="https://github.com/Gokzz-glitch/pulseai-core" \
      org.opencontainers.image.licenses="LicenseRef-Proprietary" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.created="${BUILD_DATE}"

# Defaults for the template variables in nginx.conf. envsubst only replaces variables named
# PULSEAI_*, so nginx's own $variables survive rendering.
ENV NGINX_ENVSUBST_FILTER=^PULSEAI_ \
    PULSEAI_BACKEND_UPSTREAM=backend:8000 \
    PULSEAI_CSP_CONNECT_EXTRA= \
    PULSEAI_TRUSTED_PROXY=172.16.0.0/12 \
    PULSEAI_DNS_RESOLVER=127.0.0.11

# The base image's stock server block would otherwise answer if rendering ever failed.
USER root
RUN rm -f /etc/nginx/conf.d/default.conf \
    && chown 101:0 /etc/nginx/conf.d
USER 101

COPY nginx.conf /etc/nginx/templates/default.conf.template
COPY --from=build /app/dist /usr/share/nginx/html

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD ["wget", "-q", "-O", "/dev/null", "http://127.0.0.1:8080/healthz"]
