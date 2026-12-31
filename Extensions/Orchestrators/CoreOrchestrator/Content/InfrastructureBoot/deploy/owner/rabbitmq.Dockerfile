FROM rabbitmq:4-alpine
HEALTHCHECK --interval=10s --timeout=6s --start-period=45s CMD rabbitmq-diagnostics -q ping
