ARG PHP_BASE=php:8.4.25-fpm-alpine3.24@sha256:c68b19eac3042f36ed7dc7b1240712ad83d421f59e79c73357a645b520f7f68d
ARG COMPOSER_BASE=composer:2.11.1@sha256:537fb03057ed901ae06bde7ef25af348903485ae1acc7fc789b80d8bac666f35

FROM ${COMPOSER_BASE} AS composer

FROM ${PHP_BASE} AS php-base

RUN apk add --no-cache oniguruma \
    && apk add --no-cache --virtual .build-deps $PHPIZE_DEPS oniguruma-dev \
    && docker-php-ext-install -j"$(nproc)" mbstring opcache pdo_mysql \
    && apk del .build-deps

FROM php-base AS build

ENV APP_ENV=production APP_DEBUG=false COMPOSER_ALLOW_SUPERUSER=1
WORKDIR /srv/auth

COPY --from=composer /usr/bin/composer /usr/bin/composer
COPY artisan composer.json composer.lock ./
COPY app app
COPY bootstrap bootstrap
COPY config config
COPY database database
COPY public public
COPY resources resources
COPY routes routes

RUN mkdir -p bootstrap/cache storage/framework/cache/data storage/framework/sessions storage/framework/views storage/logs \
    && composer install --no-dev --no-interaction --no-progress --prefer-dist --classmap-authoritative

FROM php-base AS runtime

RUN apk add --no-cache nginx su-exec supervisor

RUN apk add --no-cache gmp \
    && apk add --no-cache --virtual .gmp-build-deps $PHPIZE_DEPS gmp-dev \
    && docker-php-ext-install -j"$(nproc)" gmp \
    && apk del .gmp-build-deps

ENV APP_ENV=production APP_DEBUG=false LOG_CHANNEL=stderr
WORKDIR /srv/auth

COPY --from=build --chown=www-data:www-data /srv/auth /srv/auth
COPY --from=auth_runtime --chmod=0755 entrypoint.sh /usr/local/bin/auth-entrypoint
COPY --from=auth_runtime --chmod=0755 run-auth.sh /usr/local/bin/run-auth
COPY --from=laravel_runtime nginx.conf /etc/laravel-nginx.conf
COPY --from=laravel_runtime php-fpm.conf /usr/local/etc/php-fpm.d/zz-infrastructure.conf
COPY --from=laravel_runtime web-supervisor.conf /etc/laravel-web-supervisor.conf
COPY --from=auth_runtime nginx-site.conf /etc/laravel-nginx-site.conf
COPY --from=auth_runtime supervisord.conf /etc/auth-supervisord.conf
COPY --from=auth_runtime recovery-worker.conf /etc/auth-recovery-worker.conf
COPY --from=auth_runtime status-reporter.conf /etc/auth-status-reporter.conf
# Nova-Registration-Code-Provider 79c5a9afa2c2fb4c6747f4ce57c7faea08388357, offline release.
COPY --from=auth_runtime registration-provider.php /opt/celestia/registration-provider.php
RUN echo 'f46e82d7048012e8fa766233a08cb16c39fc71ecaef9c13c3e64b227021011b1  /opt/celestia/registration-provider.php' | sha256sum -c -
COPY --from=auth_runtime synthetic-status.php /opt/celestia/synthetic-status.php
COPY --from=auth_runtime report-auth-status.php /opt/celestia/report-auth-status.php

EXPOSE 8080

ENTRYPOINT ["/usr/local/bin/auth-entrypoint"]
