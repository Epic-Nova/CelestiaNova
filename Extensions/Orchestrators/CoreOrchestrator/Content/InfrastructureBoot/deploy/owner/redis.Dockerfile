FROM redis:7-alpine@sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe
CMD ["redis-server","/run/secrets/redis.conf"]
HEALTHCHECK --interval=5s --timeout=3s CMD REDISCLI_AUTH="$(cat /run/secrets/password)" redis-cli ping | grep -qx PONG
