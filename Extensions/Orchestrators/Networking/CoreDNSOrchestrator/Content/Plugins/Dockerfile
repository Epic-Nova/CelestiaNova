FROM golang:1.26.9-bookworm@sha256:d9c68c2c51161e12fd77e4c6320687c9cd86e1af1e3ad6e6cd63ff970641453c AS build
WORKDIR /src
ENV CGO_ENABLED=0 GOTOOLCHAIN=local
COPY go.mod go.sum main.go snapshot.go postgres.go geo.go ./
# Private build networks may supply their trusted root bundle as a BuildKit secret.
RUN --mount=type=secret,id=build-ca \
    if [ -f /run/secrets/build-ca ]; then export SSL_CERT_FILE=/run/secrets/build-ca; fi && \
    go build -p 3 -mod=readonly -trimpath -buildvcs=false -ldflags="-s -w" -o /coredns . && \
    go mod verify
RUN /coredns -plugins | grep -Fxq nova_geo && /coredns -plugins | grep -Fxq nova_postgres && /coredns -plugins | grep -Fxq rrl && /coredns -plugins | grep -Fxq redis_cache && \
    mkdir /licenses && \
    find /go/pkg/mod -type f \( -iname 'license*' -o -iname 'notice*' -o -iname 'copying*' \) \
        -exec cp --parents -t /licenses {} +

FROM scratch
COPY --from=build /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
COPY --from=build /licenses /usr/share/licenses
COPY --from=build /coredns /coredns
USER 65532:65532
ENTRYPOINT ["/coredns"]
