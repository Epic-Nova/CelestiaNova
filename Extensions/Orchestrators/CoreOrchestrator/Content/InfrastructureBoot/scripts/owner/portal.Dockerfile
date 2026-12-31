FROM node:24.22.3-alpine@sha256:116b800c3754b440ee0aa3ed2f20f5bf3d99a554bfd9adeea09ea8017f6e85f5 AS build
WORKDIR /srv/foundation
COPY . .
RUN npm ci --ignore-scripts --no-audit --no-fund && npm run build
WORKDIR /srv/foundation/apps/network-portal
# Astro ignores the TLS proxy's protocol without an explicit allowlist.
ARG PORTAL_HOST
RUN test -n "$PORTAL_HOST" && mv astro.config.mjs astro.base.mjs && printf '%s\n' \
    'import base from "./astro.base.mjs";' \
    'export default {...base, security:{...base.security, allowedDomains:[{hostname:process.env.PORTAL_HOST, protocol:"https"}]}};' > astro.config.mjs
RUN npm ci --ignore-scripts --no-audit --no-fund && npm run build && npm prune --omit=dev --ignore-scripts --no-audit --no-fund
FROM node:24.22.3-alpine@sha256:116b800c3754b440ee0aa3ed2f20f5bf3d99a554bfd9adeea09ea8017f6e85f5
WORKDIR /srv/foundation/apps/network-portal
COPY --from=build /srv/foundation/package.json /srv/foundation/package.json
COPY --from=build /srv/foundation/dist /srv/foundation/dist
COPY --from=build /srv/foundation/apps/network-portal/dist ./dist
COPY --from=build /srv/foundation/apps/network-portal/node_modules ./node_modules
ENV NODE_ENV=production HOST=0.0.0.0 PORT=4321
RUN mkdir -p node_modules/.astro && chown -R node:node node_modules/.astro
USER node
EXPOSE 4321
CMD ["node","dist/server/entry.mjs"]
