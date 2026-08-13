FROM node:22.23.2-bookworm-slim AS fetch

ARG DSH_VERSION=0.1.0-rc.6

RUN apt-get update \
    && apt-get install -y --no-install-recommends g++ make python3 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/dsh
COPY docker/dsh/package.json docker/dsh/package-lock.json ./
RUN npm ci --omit=dev \
    && test -f /opt/dsh/node_modules/@deepseek-ai/dsh/lib/bin.js \
    && test "$(node -p "require('./node_modules/@deepseek-ai/dsh/package.json').version")" = "$DSH_VERSION"

FROM scratch
COPY --from=fetch --chmod=0555 /usr/local/bin/node /opt/dsh/bin/node
COPY --from=fetch /opt/dsh/node_modules/ /opt/dsh/node_modules/
COPY --chmod=0444 docker/dsh/programbench.cordis.patch.yml /opt/dsh/programbench.cordis.patch.yml
