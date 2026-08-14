#!/bin/sh
set -eu

agent_uid=$(id -u agent)
agent_gid=$(id -g agent)

exec /opt/codex/vendor/codex-resources/bwrap \
    --uid "$agent_uid" \
    --gid "$agent_gid" \
    "$@"
