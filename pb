#!/bin/sh
set -eu

if ! command -v docker >/dev/null 2>&1; then
  echo "Docker is required." >&2
  exit 1
fi
if ! docker compose version >/dev/null 2>&1; then
  echo "Docker Compose v2 is required." >&2
  exit 1
fi

command_name=${1:-help}
if [ "$command_name" = "setup" ]; then
  shift
  exec docker compose build "$@" runner codex-assets dsh-assets proxy
fi

if [ "${PB_SKIP_BUILD:-0}" != "1" ]; then
  docker compose build runner codex-assets dsh-assets proxy
fi

if [ "$command_name" = "help" ]; then
  exec docker compose run --rm --no-deps runner --help
fi

exec docker compose run --rm --no-deps runner "$@"
