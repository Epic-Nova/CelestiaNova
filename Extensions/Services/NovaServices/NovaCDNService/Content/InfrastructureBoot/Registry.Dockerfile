FROM alpine:3.24

RUN apk add --no-cache nginx

COPY registry.nginx.conf /etc/registry-nginx.conf

USER nginx
EXPOSE 8080

CMD ["nginx", "-c", "/etc/registry-nginx.conf", "-g", "daemon off;"]
