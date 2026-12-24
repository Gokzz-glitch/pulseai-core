# The MQTT broker: the official Eclipse Mosquitto image plus Alpine's security updates.
#
# Upstream does not rebuild a release after publishing it. On 23 Dec 2026 both 2.0.22 (used before)
# and 2.0.23 (the newest 2.0) carried 1 critical and 33 high findings with a fix out, mostly in
# OpenSSL, which is what protects the devices' TLS. The broker binary itself is upstream's, unchanged.
# Nothing else is in the image: docker-compose.prod.yml mounts the configuration and the secrets.
FROM eclipse-mosquitto:2.0.23@sha256:6a332cc7a8dbe011cbc076180cbb76b37c6f0f55809682ea08e7980ef0112ad9
# Docker reuses this layer until the date changes. scripts/scan_images.sh fails when newer fixes are
# out: set today's date then, and rebuild.
ARG PATCHED_ON=2026-12-23
RUN echo "Alpine packages as of $PATCHED_ON" && apk upgrade --no-cache
USER 1883:1883
