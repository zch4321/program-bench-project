FROM node:22.23.2-bookworm-slim AS fetch

ARG KIMI_CODE_VERSION=0.36.0
ARG RIPGREP_VERSION=15.0.0
ARG RIPGREP_SHA256=253ad0fd5fef0d64cba56c70dccdacc1916d4ed70ad057cc525fcdb0c3bbd2a7

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/kimi
COPY docker/kimi/package.json docker/kimi/package-lock.json ./
RUN npm ci --omit=dev --omit=optional \
    && test -f /opt/kimi/node_modules/@moonshot-ai/kimi-code/dist/main.mjs \
    && test "$(node -p "require('./node_modules/@moonshot-ai/kimi-code/package.json').version")" = "$KIMI_CODE_VERSION"

# Kimi Code otherwise downloads ripgrep on first use. The benchmark task has
# no public network, so install the same pinned static binary during the build.
RUN curl --fail --location --retry 5 \
        "https://code.kimi.com/kimi-code/rg/ripgrep-${RIPGREP_VERSION}-x86_64-unknown-linux-musl.tar.gz" \
        --output /tmp/ripgrep.tar.gz \
    && echo "${RIPGREP_SHA256}  /tmp/ripgrep.tar.gz" | sha256sum --check --strict \
    && tar -xzf /tmp/ripgrep.tar.gz -C /tmp \
    && install -m 0555 \
        "/tmp/ripgrep-${RIPGREP_VERSION}-x86_64-unknown-linux-musl/rg" \
        /opt/kimi/rg

FROM scratch
COPY --from=fetch --chmod=0555 /usr/local/bin/node /opt/kimi/bin/node
COPY --from=fetch --chmod=0555 /opt/kimi/rg /opt/kimi/bin/rg
COPY --from=fetch /opt/kimi/node_modules/ /opt/kimi/node_modules/
COPY --chmod=0444 docker/kimi/programbench-agent.md /opt/kimi/programbench-agent.md
