# Bygger frontend (selfhost-konfiguration) och serverar den med nginx,
# på samma sätt som julianpoy/recipesage-selfhost:static.
FROM node:24.22-alpine AS build
WORKDIR /app
RUN npm install -g corepack@0.36.0 && corepack enable
COPY .npmrc package.json pnpm-lock.yaml ./
RUN corepack install
RUN --mount=type=cache,target=/root/.local/share/pnpm/store pnpm install --frozen-lockfile
COPY tsconfig.base.json nx.json  prisma.config.ts ./
COPY packages packages
COPY scripts scripts
ENV NX_NO_CLOUD=true NX_DAEMON=false
RUN pnpm exec prisma generate || true
RUN pnpm exec nx run frontend:build:selfhost

FROM nginx:stable-alpine
COPY --from=build /app/packages/frontend/www /usr/share/nginx/html
