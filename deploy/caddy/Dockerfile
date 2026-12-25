# PULSEAI HTTPS entrance: Caddy, compiled here (program/main.go says why), on Alpine with its updates, without root.
# Newer parts: scripts/deps/update_caddy.sh, then python scripts/image_pins.py --update, rebuild, scripts/scan_images.sh.
FROM golang:1.27-alpine@sha256:8a75a689dd0c842764e6df05ff6d8a06fd2c2824f3668352f747bef28e6b39fa AS build
WORKDIR /src
COPY program/go.mod program/go.sum ./
RUN go mod download
COPY program/main.go program/licences.sh ./
# go.sum holds the checksum of every library; readonly stops the build when it would need another one.
RUN CGO_ENABLED=0 go build -trimpath -mod=readonly -ldflags="-s -w" -o /caddy . \
    && CGO_ENABLED=0 sh licences.sh /licences "" .

FROM alpine:3.24@sha256:f59abe656b692d901e184be3445e084786602108599d2a51d229c0f5a48c71bf
# Docker reuses this layer until the date changes; scan_images.sh fails when newer fixes are out.
ARG PATCHED_ON=2026-12-24
RUN echo "Alpine packages as of $PATCHED_ON" \
    && apk upgrade --no-cache \
    && apk add --no-cache ca-certificates \
    && mkdir -p /data /config && chown 10002:10002 /data /config && chmod 0700 /data
COPY --from=build /caddy /usr/bin/caddy
COPY --from=build /licences/ /usr/share/licenses/caddy/
COPY Caddyfile /etc/caddy/Caddyfile
COPY start.sh /usr/local/bin/pulseai-tls
# Ports above 1024 need no right that the stack would have to give back to the container.
ENV XDG_DATA_HOME=/data XDG_CONFIG_HOME=/config \
    PULSEAI_HTTP_PORT=8080 PULSEAI_HTTPS_PORT=8443 PULSEAI_UPSTREAM=frontend:8080
EXPOSE 8080 8443
USER 10002:10002
ENTRYPOINT ["/bin/sh", "/usr/local/bin/pulseai-tls"]
