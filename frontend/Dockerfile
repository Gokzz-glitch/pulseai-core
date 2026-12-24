# PULSEAI dashboard image: build stage (Node) + nginx runtime that never has root.
#
# Built and run on Linux x86_64 (Docker Engine 29.10.1, 2026-12-22); scripts/compose_smoke.sh repeats
# that (see docs/ops/deployment.md for what it checks).
#
# Both base images are pinned to one exact build. Move the pins: python scripts/image_pins.py --update,
# then rebuild and scripts/scan_images.sh. Vite 8 needs Node >= 20.19 or >= 22.12; Node is not shipped.

FROM node:22-alpine@sha256:83d923b3c7447fd998cbada9d918d67f64efc7375a104f4ce681f0e8cd496400 AS build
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
# The official image, not nginxinc/nginx-unprivileged: on 2026-12-23 that one still shipped nginx 1.30.6 of
# October, three security releases behind. The official image had 1.30.9 on the day it came out.
FROM nginx:1.30-alpine@sha256:83cc137be6094da4a311e2882a048eb15d463ff06250f4c05dd611d27468bdce AS runtime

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

# Alpine's security updates, and out goes what the dashboard never uses: four nginx modules that
# nginx.conf does not load, with the image and XML libraries behind them, and curl.
# Docker reuses this layer until the date changes; scan_images.sh fails when newer fixes are out.
ARG PATCHED_ON=2026-12-23
RUN echo "Alpine packages as of $PATCHED_ON" \
    && apk del --no-cache curl nginx-module-geoip nginx-module-image-filter nginx-module-njs nginx-module-xslt \
    && apk upgrade --no-cache

# nginx as uid 101 from the first instruction on: no `user` line (it needs root), and the pid file and the
# buffers go to /tmp, the only writable place in a read-only container. nginx.conf listens on 8080.
# The base image's stock server block goes too: it would answer if rendering the template ever failed.
RUN sed -i -e '/^user /d' -e 's,^pid .*,pid /tmp/nginx.pid;,' \
        -e '/^http {/a client_body_temp_path /tmp/client_temp; proxy_temp_path /tmp/proxy_temp; fastcgi_temp_path /tmp/fastcgi_temp; uwsgi_temp_path /tmp/uwsgi_temp; scgi_temp_path /tmp/scgi_temp;' \
        /etc/nginx/nginx.conf \
    && rm -f /etc/nginx/conf.d/default.conf \
    && chown 101:0 /etc/nginx/conf.d
USER 101
RUN nginx -t && rm -rf /tmp/*

COPY nginx.conf /etc/nginx/templates/default.conf.template
COPY --from=build /app/dist /usr/share/nginx/html

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD ["wget", "-q", "-O", "/dev/null", "http://127.0.0.1:8080/healthz"]
