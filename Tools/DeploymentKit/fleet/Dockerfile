# Build with Tools/DeploymentKit as the context.
FROM ubuntu:24.04@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09
RUN --mount=type=secret,id=proxy_ca,mode=0444 sh -ec 'if test -f /run/secrets/proxy_ca; then sed -i "s|http://|https://|g" /etc/apt/sources.list.d/ubuntu.sources; echo "Acquire::https::CaInfo \"/run/secrets/proxy_ca\";" >/etc/apt/apt.conf.d/99tmp; fi; apt-get update -o Acquire::Retries=1; apt-get install -y --no-install-recommends python3-minimal libpython3-stdlib libpcsclite1 iproute2; rm -rf /var/lib/apt/lists/* /etc/apt/apt.conf.d/99tmp'
RUN install -d -o 10001 -g 10001 -m 0700 /state && install -d -m 0755 /var/lib/celestia-fleet && command -v gpgv
WORKDIR /opt/celestia-fleet
RUN --mount=type=bind,from=wheels,source=/,target=/wheels \
    echo '0779a7c1fafd805672796085560d290213a465e4f6f76a6fb19e378d8041a14f  /wheels/pika-1.3.2-py3-none-any.whl' | sha256sum -c - && \
    python3 -m zipfile -e /wheels/pika-1.3.2-py3-none-any.whl /opt/celestia-fleet
COPY --chmod=0644 celestia_release.py fleet_*.py role_bundle.py ./
COPY --from=wheels --chmod=0755 /contentforge-bootstrap ./contentforge-bootstrap
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
ENTRYPOINT ["/usr/bin/python3","/opt/celestia-fleet/fleet_node.py"]
CMD ["/etc/celestia-fleet/host.json"]
