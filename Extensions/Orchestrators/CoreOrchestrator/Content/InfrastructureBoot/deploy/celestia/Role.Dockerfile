ARG CELESTIA_RUNTIME_IMAGE=ubuntu:24.04
FROM ${CELESTIA_RUNTIME_IMAGE}
ARG CELESTIA_SQLITE_RUNTIME=0

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl \
    && if [ "$CELESTIA_SQLITE_RUNTIME" = 1 ]; then apt-get install -y --no-install-recommends libsqlite3-0; fi \
    && rm -rf /var/lib/apt/lists/*

ARG CELESTIA_CDN_STATE_UID=1000
ARG CELESTIA_CDN_STATE_GID=1000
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
