ARG NOVAVERSE_PHP_IMAGE
FROM ${NOVAVERSE_PHP_IMAGE} AS php-dependencies

FROM php-dependencies AS app
WORKDIR /srv/novaverse
COPY --chown=0:0 site/ /srv/novaverse/
COPY --from=php-dependencies --chown=0:0 /var/www/html/vendor/ /srv/novaverse/vendor/
COPY --chown=0:0 start.php fpm.conf /opt/novaverse/
RUN cmp composer.lock /var/www/html/composer.lock \
    && install -d -m 0700 -o 82 -g 82 /var/opt/novaverse \
    && touch /var/opt/novaverse/.initialized \
    && chown 82:82 /var/opt/novaverse/.initialized \
    && test -f vendor/autoload.php && test -f public/build/manifest.json \
    && php -r 'exit(extension_loaded("pdo_sqlite") ? 0 : 1);'
ENTRYPOINT ["php", "/opt/novaverse/start.php"]

FROM nginx:1.30.8-alpine3.24 AS web
COPY --chown=0:0 site/public/ /srv/novaverse/public/
COPY --chown=0:0 nginx.conf /etc/novaverse/nginx.conf
ENTRYPOINT ["nginx", "-g", "daemon off;", "-c", "/etc/novaverse/nginx.conf"]
