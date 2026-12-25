# PULSEAI monitoring: Prometheus and Alertmanager, compiled here (README.md says why), on Alpine with its updates,
# without root. One image for the two services of deploy/compose.monitoring.yml.
# Newer parts: scripts/deps/update_monitoring.sh, then python scripts/image_pins.py --update, rebuild, scripts/scan_images.sh.
FROM golang:1.27-alpine@sha256:8a75a689dd0c842764e6df05ff6d8a06fd2c2824f3668352f747bef28e6b39fa AS build
WORKDIR /src
COPY program/prometheus/go.mod program/prometheus/go.sum prometheus/
COPY program/alertmanager/go.mod program/alertmanager/go.sum alertmanager/
RUN cd prometheus && go mod download && cd ../alertmanager && go mod download
COPY program/build.sh program/licences.sh program/web-pages.sha256 ./
RUN sh build.sh

FROM alpine:3.24@sha256:f59abe656b692d901e184be3445e084786602108599d2a51d229c0f5a48c71bf
# Docker reuses this layer until the date changes; scan_images.sh fails when newer fixes are out.
ARG PATCHED_ON=2026-12-25
# tzdata: Alertmanager needs it for clinic hours in local time.
RUN echo "Alpine packages as of $PATCHED_ON" \
    && apk upgrade --no-cache \
    && apk add --no-cache ca-certificates tzdata \
    && mkdir -p /prometheus /alertmanager \
    && chown 10003:10003 /prometheus && chown 10004:10004 /alertmanager && chmod 0700 /prometheus /alertmanager
COPY --from=build /out/ /
COPY prometheus.yml /etc/prometheus/prometheus.yml
USER 10003:10003
CMD ["prometheus", "--config.file=/etc/prometheus/prometheus.yml", "--storage.tsdb.path=/prometheus"]
