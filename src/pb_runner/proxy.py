import json
import os
from typing import Any
from urllib.parse import urlencode, urlparse

ALLOWED_PATHS = {
    "responses": {
        "/responses",
        "/responses/compact",
        "/v1/responses",
        "/v1/responses/compact",
    },
    "chat_completions": {
        "/chat/completions",
        "/v1/chat/completions",
    },
}
REMOTE_TOOL_TYPES = {
    "code_interpreter",
    "computer_use",
    "computer_use_preview",
    "connector",
    "file_search",
    "image_generation",
    "mcp",
    "web_search",
    "web_search_preview",
}
HOP_BY_HOP_HEADERS = {
    "authorization",
    "connection",
    "content-length",
    "host",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
}


def is_allowed_path(path: str, api_mode: str = "responses") -> bool:
    return path in ALLOWED_PATHS.get(api_mode, set())


def blocked_tool_types(payload: Any) -> set[str]:
    if not isinstance(payload, dict):
        return set()
    blocked: set[str] = set()
    tools = payload.get("tools", [])
    if not isinstance(tools, list):
        return blocked
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        tool_type = str(tool.get("type", ""))
        if tool_type in REMOTE_TOOL_TYPES or tool_type.startswith("web_search"):
            blocked.add(tool_type)
    return blocked


def build_upstream_url(
    base_url: str, incoming_path: str, query_params: dict[str, str]
) -> str:
    parsed = urlparse(base_url)
    path = incoming_path
    if parsed.path.rstrip("/").endswith("/v1") and path.startswith("/v1/"):
        path = path[3:]
    url = f"{base_url.rstrip('/')}{path}"
    if query_params:
        url = f"{url}?{urlencode(query_params)}"
    return url


def _json_env(name: str) -> dict[str, str]:
    raw = os.environ.get(name, "{}")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise TypeError(f"{name} must contain a JSON object")
    return {str(key): str(item) for key, item in value.items()}


def _upstream_headers(client_headers: Any) -> dict[str, str]:
    headers = {
        key: value
        for key, value in client_headers.items()
        if key.lower() not in HOP_BY_HOP_HEADERS
    }
    headers.update(_json_env("UPSTREAM_HEADERS_JSON"))
    auth_header = os.environ.get("UPSTREAM_AUTH_HEADER", "Authorization")
    auth_scheme = os.environ.get("UPSTREAM_AUTH_SCHEME", "Bearer").strip()
    api_key = os.environ["UPSTREAM_API_KEY"]
    headers[auth_header] = f"{auth_scheme} {api_key}".strip()
    return headers


async def _close_stream(response: Any, client: Any) -> None:
    await response.aclose()
    await client.aclose()


def create_app() -> Any:
    import httpx
    from fastapi import FastAPI, HTTPException, Request
    from fastapi.responses import JSONResponse, StreamingResponse
    from starlette.background import BackgroundTask

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    api_mode = os.environ.get("PB_PROXY_API_MODE", "responses")
    if api_mode not in ALLOWED_PATHS:
        raise ValueError(f"Unsupported PB_PROXY_API_MODE: {api_mode}")

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/{path:path}")
    async def forward(path: str, request: Request) -> Any:
        incoming_path = f"/{path}"
        if not is_allowed_path(incoming_path, api_mode):
            raise HTTPException(status_code=404, detail="Path is not allowed")

        expected = f"Bearer {os.environ['PB_PROXY_TOKEN']}"
        if request.headers.get("authorization") != expected:
            raise HTTPException(status_code=401, detail="Invalid proxy credential")

        body = await request.body()
        if len(body) > int(
            os.environ.get("PB_PROXY_MAX_BODY_BYTES", str(128 * 1024 * 1024))
        ):
            raise HTTPException(status_code=413, detail="Request body is too large")
        try:
            payload = json.loads(body)
        except json.JSONDecodeError as exc:
            raise HTTPException(
                status_code=400, detail="Expected a JSON request"
            ) from exc
        if blocked := blocked_tool_types(payload):
            return JSONResponse(
                status_code=403,
                content={
                    "error": {
                        "message": f"Remote tools are disabled: {', '.join(sorted(blocked))}"
                    }
                },
            )

        timeout = httpx.Timeout(
            connect=float(os.environ.get("UPSTREAM_CONNECT_TIMEOUT_SECONDS", "30")),
            read=None,
            write=float(os.environ.get("UPSTREAM_WRITE_TIMEOUT_SECONDS", "300")),
            pool=float(os.environ.get("UPSTREAM_POOL_TIMEOUT_SECONDS", "30")),
        )
        client = httpx.AsyncClient(timeout=timeout, follow_redirects=False)
        upstream_request = client.build_request(
            "POST",
            build_upstream_url(
                os.environ["UPSTREAM_BASE_URL"],
                incoming_path,
                _json_env("UPSTREAM_QUERY_JSON"),
            ),
            headers=_upstream_headers(request.headers),
            content=body,
        )
        try:
            response = await client.send(upstream_request, stream=True)
        except Exception:
            await client.aclose()
            raise
        response_headers = {
            key: value
            for key, value in response.headers.items()
            if key.lower() not in HOP_BY_HOP_HEADERS
        }
        return StreamingResponse(
            response.aiter_raw(),
            status_code=response.status_code,
            headers=response_headers,
            background=BackgroundTask(_close_stream, response, client),
        )

    return app


app = create_app()


def main() -> None:
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8080, access_log=True)


if __name__ == "__main__":
    main()
