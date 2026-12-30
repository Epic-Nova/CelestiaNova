FROM node:24.22.3-alpine@sha256:116b800c3754b440ee0aa3ed2f20f5bf3d99a554bfd9adeea09ea8017f6e85f5 AS build
WORKDIR /app
COPY . .
RUN npm ci --no-audit --no-fund
ARG PUBLIC_API_URL
ENV ASTRO_TELEMETRY_DISABLED=1
RUN rm -rf dist && npm run build && mkdir /release \
 && if [ -f dist/server/entry.mjs ]; then \
      npm prune --omit=dev --ignore-scripts --no-audit --no-fund && mv node_modules package.json /release/; \
    else \
      test ! -e dist/server && test -f dist/index.html; \
    fi \
 && mv dist /release/

FROM node:24.22.3-alpine@sha256:116b800c3754b440ee0aa3ed2f20f5bf3d99a554bfd9adeea09ea8017f6e85f5
WORKDIR /app
RUN apk add --no-cache nginx
COPY .celestia/astro-nginx.conf /etc/nginx/nginx.conf
COPY --from=build /release/ ./
ENV NODE_ENV=production HOST=0.0.0.0 PORT=4321
USER node
EXPOSE 4321
CMD ["sh","-ec","if [ -f dist/server/entry.mjs ]; then exec node dist/server/entry.mjs; else exec nginx -g 'daemon off;'; fi"]
