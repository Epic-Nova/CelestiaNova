FROM alpine:3.24

RUN apk add --no-cache bash iproute2 wireguard-tools
COPY --chmod=0755 tunnel /usr/local/bin/tunnel
ENTRYPOINT ["/usr/local/bin/tunnel"]
