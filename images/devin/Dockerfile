# hyvv `devin` bee image: the ordinary bee image plus the Devin CLI (Cognition),
# pinned by version and sha256 from the official manifest
# https://static.devin.ai/cli/3000.17.16/manifest.json (x86_64-unknown-linux).
# No credential is baked in: the launcher uploads the configured
# devin_credentials_file into each attempt's sandbox and deletes it after the run.
#
#   docker build -t cua-bee-devin:node24-oc1.18.32-dv3000.17.16 images/devin
ARG BASE=cua-bee:node24-oc1.18.32
FROM ${BASE}

ARG DEVIN_VERSION=3000.17.16
ARG DEVIN_SHA256=5cba0c2d804949ef864fc6933efd61fddfd0b413fbc4d66e8c9a966895f6b9f1

USER root
RUN set -eux; \
    curl -fsSL -o /tmp/devin.tar.gz \
      "https://static.devin.ai/cli/${DEVIN_VERSION}/devin-${DEVIN_VERSION}-x86_64-unknown-linux.tar.gz"; \
    echo "${DEVIN_SHA256}  /tmp/devin.tar.gz" | sha256sum -c -; \
    mkdir -p "/opt/devin/${DEVIN_VERSION}"; \
    tar -xzf /tmp/devin.tar.gz -C "/opt/devin/${DEVIN_VERSION}"; \
    rm -f /tmp/devin.tar.gz; \
    ln -sf "/opt/devin/${DEVIN_VERSION}/bin/devin" /usr/local/bin/devin; \
    devin --version

LABEL org.opencontainers.image.title="cua-bee-devin" \
      io.hyvv.harness="devin" \
      io.hyvv.devin.version="${DEVIN_VERSION}" \
      io.hyvv.devin.sha256="${DEVIN_SHA256}"
