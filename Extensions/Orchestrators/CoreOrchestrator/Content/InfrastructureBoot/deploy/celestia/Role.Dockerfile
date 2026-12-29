ARG CELESTIA_RUNTIME_IMAGE=ubuntu:24.04
FROM ${CELESTIA_RUNTIME_IMAGE}
ARG CELESTIA_SQLITE_RUNTIME=0

# Inspect the verified release without copying it into the dependency layer.
RUN --mount=type=bind,from=celestia_release,target=/release,ro \
    services=/release/Extensions/Services/Infrastructure \
    && set -- ca-certificates curl \
    && if [ "$CELESTIA_SQLITE_RUNTIME" = 1 ]; then set -- "$@" libsqlite3-0; fi \
    && if [ -d "$services/NovaFleetRegistryService" ] || [ -d "$services/NovaPackageService" ]; then set -- "$@" python3 python3-pika iproute2; fi \
    && if [ -d "$services/NovaPackageService" ]; then set -- "$@" gpgv; fi \
    && apt-get update \
    && apt-get install -y --no-install-recommends "$@" \
    && rm -rf /var/lib/apt/lists/*

ARG CELESTIA_CDN_STATE_UID=1000
ARG CELESTIA_CDN_STATE_GID=1000
COPY private_health.py /opt/private_health.py
COPY --from=celestia_release / /opt/celestianova/
RUN test -x /opt/celestianova/bin/CelestiaNova \
    && test -d /opt/celestianova/Extensions \
    && mkdir -p /opt/celestianova/Content/Logs /run/celestia \
    && if [ "$CELESTIA_SQLITE_RUNTIME" = 1 ]; then install -d -m 0700 -o "$CELESTIA_CDN_STATE_UID" -g "$CELESTIA_CDN_STATE_GID" /var/lib/celestia-cdn; fi

ENV CELESTIA_RUNTIME_ROOT=/run/celestia \
    LD_LIBRARY_PATH=/opt/celestianova/Binaries:/opt/celestianova/lib \
    HOME=/run/celestia
WORKDIR /opt/celestianova
USER 1000:1000
ENTRYPOINT ["/opt/celestianova/bin/CelestiaNova"]
