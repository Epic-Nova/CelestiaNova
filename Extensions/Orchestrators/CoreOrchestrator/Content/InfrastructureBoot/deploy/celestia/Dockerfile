ARG CELESTIA_RUNTIME_IMAGE=ubuntu:24.04
FROM ${CELESTIA_RUNTIME_IMAGE}

RUN apt-get update \
    && curl_runtime=libcurl4 \
    && if apt-cache show libcurl4t64 >/dev/null 2>&1; then curl_runtime=libcurl4t64; fi \
    && apt-get install -y --no-install-recommends ca-certificates openssl curl gpgv iproute2 python3 python3-pika bind9-dnsutils postgresql-client "$curl_runtime" \
    && rm -rf /var/lib/apt/lists/* \
    && install -d -o 10001 -g 10001 -m 0700 /state /var/lib/celestianova/content /var/lib/celestianova/status

COPY --from=celestia_release / /opt/celestianova/
# The Primary runs as 10001 even if the owner staged the sources under umask 077.
COPY --chmod=0644 owner_runtime.py private_health.py daemon.py /opt/infrastructureboot/
COPY --chmod=0644 dashboard.py dashboard-menus.json dashboard-menus.schema.json dashboard_sites.py dashboard_dns.py dashboard_inject.py dashboard_origin.py dashboard_keys.py dashboard_ops.py dashboard_ops_worker.py owner_dashboard.py owner_dns.py /opt/infrastructureboot/
COPY --chmod=0644 dashboard_traefik.py dashboard_servers.py dashboard_storage.py network_directory.py /opt/infrastructureboot/
COPY --chmod=0644 mesh_control.py server_registry.py topology.py websites.py /opt/infrastructureboot/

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
HEALTHCHECK --start-period=45s --interval=10s --timeout=6s CMD ["python3", "/opt/infrastructureboot/daemon.py", "--healthcheck"]
ENTRYPOINT ["python3", "/opt/infrastructureboot/daemon.py"]
