# syntax=docker/dockerfile:1

# The official signal-cli native release (x86_64), pinned by version and SHA-256. The
# archive was checked against its GPG signature when the hash was pinned
# (docs/operations/hosting-frank.md, "Signal sidecar").
FROM python:3.13-slim AS signal-cli
ARG SIGNAL_CLI_VERSION=0.14.10
ADD --checksum=sha256:db9297789c5bbc6131df505d2f37abe43efa0b54200585f5e56b478e1cd93916 \
    https://github.com/AsamK/signal-cli/releases/download/v${SIGNAL_CLI_VERSION}/signal-cli-${SIGNAL_CLI_VERSION}-Linux-native.tar.gz \
    /tmp/signal-cli.tar.gz
RUN tar -xzf /tmp/signal-cli.tar.gz -C /usr/local/bin signal-cli \
    && chown root:root /usr/local/bin/signal-cli && chmod 0755 /usr/local/bin/signal-cli

FROM python:3.13-slim
ARG GIT_SHA=unknown
LABEL org.opencontainers.image.source="https://github.com/jstockdi/hazelst" \
      org.opencontainers.image.revision="${GIT_SHA}"
COPY --from=signal-cli /usr/local/bin/signal-cli /usr/local/bin/signal-cli
COPY shim.py /app/shim.py
# A uid of its own: hazelst (65532) could not read the store even if it were mounted there.
RUN mkdir /store && chown 65533:65533 /store && chmod 0700 /store
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp
USER 65533:65533
EXPOSE 8081
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python", "/app/shim.py", "healthcheck"]
ENTRYPOINT ["python", "/app/shim.py"]
CMD ["serve"]
