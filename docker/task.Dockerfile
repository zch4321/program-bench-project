ARG AGENT_ASSET_IMAGE=scratch
ARG TASK_IMAGE=scratch

FROM ${AGENT_ASSET_IMAGE} AS agent
FROM ${TASK_IMAGE}

COPY --from=agent /opt/ /opt/
COPY --chmod=0555 bwrap-agent-wrapper.sh /opt/pb/bwrap-agent-wrapper.sh

# Codex uses bubblewrap for split read/write permission profiles on Linux. The
# bundled build deliberately does not support setuid mode. Codex itself runs as
# root so bubblewrap can create the namespace, while this wrapper drops every
# model-generated command back to the task's unprivileged `agent` user.
USER root
RUN if [ -f /opt/codex/vendor/codex-resources/bwrap ]; then \
        cp /opt/pb/bwrap-agent-wrapper.sh /usr/local/bin/bwrap; \
        chmod 0555 /usr/local/bin/bwrap \
            /opt/codex/vendor/codex-resources/bwrap; \
    fi \
    && rm -f /opt/pb/bwrap-agent-wrapper.sh
USER agent
