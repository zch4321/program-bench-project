ARG CODEX_ASSET_IMAGE=scratch
ARG TASK_IMAGE=scratch

FROM ${CODEX_ASSET_IMAGE} AS codex
FROM ${TASK_IMAGE}

COPY --from=codex /opt/codex/ /opt/codex/
# Codex uses bubblewrap for split read/write permission profiles on Linux.
# Keep both its preferred PATH copy and vendored fallback setuid-root; the
# task container grants only the namespace capabilities bubblewrap needs.
COPY --from=codex --chmod=4755 /opt/codex/vendor/codex-resources/bwrap /usr/local/bin/bwrap
COPY --from=codex --chmod=4755 /opt/codex/vendor/codex-resources/bwrap /opt/codex/vendor/codex-resources/bwrap
