ARG AGENT_ASSET_IMAGE=scratch
ARG TASK_IMAGE=scratch

FROM ${AGENT_ASSET_IMAGE} AS agent
FROM ${TASK_IMAGE}

COPY --from=agent /opt/ /opt/

# Codex uses bubblewrap for split read/write permission profiles on Linux.
# Other harness assets do not ship it, so normalize the permissions only when
# the selected agent asset contains the Codex binary.
USER root
RUN if [ -f /opt/codex/vendor/codex-resources/bwrap ]; then \
        cp /opt/codex/vendor/codex-resources/bwrap /usr/local/bin/bwrap; \
        chmod 4755 /usr/local/bin/bwrap \
            /opt/codex/vendor/codex-resources/bwrap; \
    fi
USER agent
