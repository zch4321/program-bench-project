FROM node:22-bookworm-slim AS fetch

ARG CODEX_VERSION=0.147.0
WORKDIR /tmp/codex
RUN npm pack "@openai/codex@${CODEX_VERSION}-linux-x64" --silent \
    && mkdir /tmp/extracted \
    && tar -xzf ./*.tgz -C /tmp/extracted \
    && test -x /tmp/extracted/package/vendor/x86_64-unknown-linux-musl/bin/codex

FROM debian:bookworm-slim
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates \
    && mkdir -p /opt/codex \
    && cp /etc/ssl/certs/ca-certificates.crt /opt/codex/ca-certificates.crt \
    && rm -rf /var/lib/apt/lists/*
COPY --from=fetch --chmod=0555 /tmp/extracted/package/vendor/x86_64-unknown-linux-musl/ /opt/codex/vendor/

ENV CODEX_HOME=/openai-auth \
    HOME=/tmp
VOLUME ["/openai-auth"]
ENTRYPOINT ["/opt/codex/vendor/bin/codex"]
