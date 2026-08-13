FROM docker:29.0.4-cli AS docker-cli
FROM ghcr.io/astral-sh/uv:0.11.28 AS uv

FROM python:3.12-slim-bookworm

ARG PROGRAMBENCH_VERSION=1.2.4

COPY --from=docker-cli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=docker-cli /usr/local/libexec/docker/cli-plugins /usr/local/libexec/docker/cli-plugins
COPY --from=uv /uv /uvx /usr/local/bin/

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git tar \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

COPY pyproject.toml uv.lock /app/
COPY src /app/src
RUN uv sync --frozen --no-dev --no-editable \
    && test "$(python -c 'import importlib.metadata; print(importlib.metadata.version("programbench"))')" = "$PROGRAMBENCH_VERSION"

COPY configs /app/configs
COPY docker /app/docker
COPY prompts /app/prompts

ENV PYTHONUNBUFFERED=1 \
    PB_PROJECT_ROOT=/app \
    PB_OUTPUT_ROOT=/runs \
    PB_PROMPT_PATH=/app/prompts/programbench.md \
    PB_TASK_DOCKERFILE=/app/docker/task.Dockerfile

VOLUME ["/runs"]
ENTRYPOINT ["pb-runner"]
CMD ["--help"]
