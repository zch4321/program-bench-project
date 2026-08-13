ARG CODEX_ASSET_IMAGE=scratch
ARG TASK_IMAGE=scratch

FROM ${CODEX_ASSET_IMAGE} AS codex
FROM ${TASK_IMAGE}

COPY --from=codex /opt/codex/ /opt/codex/
