FROM debian:trixie-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends iproute2 wireguard-tools nftables \
    && rm -rf /var/lib/apt/lists/*
COPY --chmod=0755 tunnel /usr/local/bin/tunnel
ENTRYPOINT ["/usr/local/bin/tunnel"]
