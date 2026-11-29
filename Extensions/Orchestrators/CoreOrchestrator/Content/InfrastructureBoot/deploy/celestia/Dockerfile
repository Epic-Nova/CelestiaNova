ARG CELESTIA_RUNTIME_IMAGE=ubuntu:24.04
FROM ${CELESTIA_RUNTIME_IMAGE}

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates openssl python3 \
    && rm -rf /var/lib/apt/lists/* \
    && install -d -o 10001 -g 10001 -m 0700 /var/lib/celestianova/content /var/lib/celestianova/status

COPY --from=celestia_release / /opt/celestianova/
COPY daemon.py /opt/infrastructureboot/daemon.py
COPY topology.py /opt/infrastructureboot/topology.py
COPY websites.py /opt/infrastructureboot/websites.py

RUN test -x /opt/celestianova/bin/CelestiaNova \
    && test -d /opt/celestianova/Binaries \
    && test -d /opt/celestianova/Extensions \
    && mkdir -p /opt/celestianova/Content/Logs

ENV CELESTIA_RUNTIME_ROOT=/var/lib/celestianova/content \
    CELESTIA_STATUS_API_ENABLED=1 \
    CELESTIA_STATUS_PORT=9080 \
    LD_LIBRARY_PATH=/opt/celestianova/Binaries:/opt/celestianova/lib \
    HOME=/var/lib/celestianova

USER 10001:10001
WORKDIR /opt/celestianova
ENTRYPOINT ["python3", "/opt/infrastructureboot/daemon.py"]
