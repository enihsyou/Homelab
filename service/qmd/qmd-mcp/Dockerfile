FROM zricethezav/gitleaks:v8.30.1 AS scanner
FROM node:22-bookworm AS build
ENV npm_config_build_from_source=true npm_config_nodedir=/usr/local
WORKDIR /app
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./
RUN corepack enable && pnpm install --frozen-lockfile --prod

FROM node:22-bookworm-slim
WORKDIR /app
RUN install -d -o node -g node -m 0700 /index
COPY --from=build /app /app
COPY --from=scanner /usr/bin/gitleaks /usr/local/bin/
COPY *.mjs *.toml ./
USER node
CMD ["node", "server.mjs"]
