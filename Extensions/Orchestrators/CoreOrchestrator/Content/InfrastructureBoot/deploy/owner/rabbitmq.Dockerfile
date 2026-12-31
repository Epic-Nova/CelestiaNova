FROM rabbitmq:4-alpine@sha256:8080b109cf21c965a4bc0015e93b1b64c07f435b1586a959990f7de742934b43
HEALTHCHECK --interval=10s --timeout=6s --start-period=45s CMD rabbitmq-diagnostics -q ping
