FROM ghcr.io/astral-sh/uv:0.11.28 AS uv
FROM python:3.12-slim-bookworm

COPY --from=uv /uv /uvx /usr/local/bin/
RUN useradd --create-home --uid 10001 pbproxy

WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

COPY pyproject.toml uv.lock /app/
COPY src /app/src
RUN uv sync --frozen --no-dev --extra proxy --no-editable \
    && chown -R pbproxy:pbproxy /app

USER pbproxy
EXPOSE 8080
CMD ["python", "-m", "pb_runner.proxy"]
