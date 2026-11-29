FROM node:24.22.3-alpine@sha256:116b800c3754b440ee0aa3ed2f20f5bf3d99a554bfd9adeea09ea8017f6e85f5
WORKDIR /srv/registry
COPY package.json package-lock.json ./
RUN npm ci --omit=dev --ignore-scripts --no-audit --no-fund && mkdir -p /state && chown node:node /state
COPY attachment-state.mjs backends.mjs install-catalog.mjs keyforge.mjs server.mjs storage.mjs workload-token.mjs ./
USER node
ENV REGISTRY_BIND_ADDRESS=0.0.0.0 REGISTRY_STATE_DIRECTORY=/state
EXPOSE 8076
CMD ["node", "/srv/registry/server.mjs"]
