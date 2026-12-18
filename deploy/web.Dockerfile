# syntax=docker/dockerfile:1
FROM node:24-bookworm-slim AS build
WORKDIR /app
COPY services/frontend/package.json services/frontend/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci
COPY services/frontend/ ./
RUN npm run build && rm -rf dist/design-book && find dist -name '*.map' -delete

# Rebuild the upstream Caddy release with patched Go and dependency versions.
FROM golang:1.27.5-alpine AS caddy-build
ARG CADDY_VERSION=v2.11.9
WORKDIR /build
RUN --mount=type=cache,target=/go/pkg/mod \
    --mount=type=cache,target=/root/.cache/go-build \
    go mod init andruha-web \
    && go get "github.com/caddyserver/caddy/v2/cmd/caddy@${CADDY_VERSION}" \
        github.com/klauspost/compress@v1.20.2 golang.org/x/net@v0.64.0 \
    && CGO_ENABLED=0 go build -trimpath -o /out/caddy github.com/caddyserver/caddy/v2/cmd/caddy

FROM caddy:2-alpine
RUN apk upgrade --no-cache
COPY --from=caddy-build /out/caddy /usr/bin/caddy
COPY deploy/Caddyfile /etc/caddy/Caddyfile
COPY --from=build /app/dist /srv
