ARG AGENT_ASSET_IMAGE=scratch
ARG TASK_IMAGE=scratch

FROM ${AGENT_ASSET_IMAGE} AS agent
FROM ${TASK_IMAGE}

COPY --from=agent /opt/ /opt/
