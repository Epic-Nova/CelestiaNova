RUN go build -p 2 -mod=readonly -trimpath -buildvcs=false -o /coredns . && go mod verify && /coredns -plugins | grep -Fxq nova_postgres
FROM alpine:3.22@sha256:49340b346798875b5592e5d420241f2f9cfba5f47e62ebb1446a1b34734e898f
COPY --from=build /coredns /coredns
USER 65532:65532
HEALTHCHECK --interval=5s --timeout=3s CMD wget -q -O - http://127.0.0.1:8080/health | grep -q OK
ENTRYPOINT ["/coredns","-conf","/run/secrets/Corefile"]
