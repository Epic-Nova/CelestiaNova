FROM golang:1.26.9-bookworm@sha256:d9c68c2c51161e12fd77e4c6320687c9cd86e1af1e3ad6e6cd63ff970641453c AS build
WORKDIR /src
ENV CGO_ENABLED=0 GOTOOLCHAIN=local
COPY go.mod go.sum main.go mdns.patch build.sh ./
RUN --mount=type=secret,id=build-ca \
    if [ -f /run/secrets/build-ca ]; then export SSL_CERT_FILE=/run/secrets/build-ca; fi && \
    sh build.sh /coredns
RUN /coredns -plugins | grep -Fxq mdns && /coredns -plugins | grep -Fxq recursor && \
    mkdir /licenses && find /go/pkg/mod -type f \( -iname 'license*' -o -iname 'notice*' -o -iname 'copying*' \) \
        -exec cp --parents -t /licenses {} +

FROM scratch
COPY --from=build /licenses /usr/share/licenses
COPY --from=build --chmod=0555 /coredns /coredns
USER 65534:65534
ENTRYPOINT ["/coredns","-conf","/Corefile"]
