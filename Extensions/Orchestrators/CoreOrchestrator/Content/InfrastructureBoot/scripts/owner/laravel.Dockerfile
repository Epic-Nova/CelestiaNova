FROM composer:2.11.1@sha256:537fb03057ed901ae06bde7ef25af348903485ae1acc7fc789b80d8bac666f35 AS composer
FROM node:24.22.3-alpine@sha256:116b800c3754b440ee0aa3ed2f20f5bf3d99a554bfd9adeea09ea8017f6e85f5 AS assets
WORKDIR /code
COPY . .
RUN mkdir -p public/build && if [ -f package-lock.json ]; then npm ci --no-audit --no-fund && npm run build --if-present; fi
FROM php:8.4.25-fpm-alpine3.24@sha256:c68b19eac3042f36ed7dc7b1240712ad83d421f59e79c73357a645b520f7f68d
WORKDIR /srv/site
COPY --from=composer /usr/bin/composer /usr/bin/composer
RUN apk add --no-cache nginx supervisor icu-libs libzip oniguruma git unzip libpng libjpeg-turbo freetype libpq gmp \
 && apk add --no-cache --virtual .builder $PHPIZE_DEPS icu-dev libzip-dev oniguruma-dev libpng-dev libjpeg-turbo-dev freetype-dev postgresql-dev gmp-dev linux-headers \
 && docker-php-ext-configure gd --with-jpeg --with-freetype \
 && docker-php-ext-install -j2 pdo_mysql pdo_pgsql intl mbstring pcntl bcmath zip gd opcache gmp \
 && pecl install redis && docker-php-ext-enable redis && apk del .builder
COPY . .
COPY --from=assets /code/public/build ./public/build
RUN mkdir -p storage/app/public storage/framework/cache/data storage/framework/sessions storage/framework/views storage/logs bootstrap/cache \
 && COMPOSER_ALLOW_SUPERUSER=1 composer install --prefer-dist --no-dev --no-interaction --no-progress --optimize-autoloader --no-scripts \
 && php artisan package:discover && chown -R www-data:www-data storage bootstrap/cache \
 && sed -i 's/^listen = .*/listen = 127.0.0.1:9000/' /usr/local/etc/php-fpm.d/zz-docker.conf
COPY .celestia/nginx.conf /etc/nginx/nginx.conf
COPY .celestia/supervisor.conf /etc/supervisor.conf
ENV APP_ENV=production APP_DEBUG=false LOG_CHANNEL=stderr
USER www-data
EXPOSE 8080
CMD ["/usr/bin/supervisord","-c","/etc/supervisor.conf"]
