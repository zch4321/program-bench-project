from pb_runner.proxy import blocked_tool_types, build_upstream_url, is_allowed_path


def test_proxy_allows_only_responses_paths() -> None:
    assert is_allowed_path("/v1/responses")
    assert is_allowed_path("/v1/responses/compact")
    assert not is_allowed_path("/v1/chat/completions")
    assert not is_allowed_path("/anything")


def test_proxy_chat_mode_allows_only_chat_completions() -> None:
    assert is_allowed_path("/v1/chat/completions", "chat_completions")
    assert is_allowed_path("/chat/completions", "chat_completions")
    assert not is_allowed_path("/v1/responses", "chat_completions")
    assert not is_allowed_path("/anything", "chat_completions")


def test_proxy_blocks_remote_tools_but_allows_local_shell() -> None:
    payload = {
        "tools": [
            {"type": "local_shell"},
            {"type": "function", "name": "apply_patch"},
            {"type": "web_search_preview"},
            {"type": "file_search"},
        ]
    }

    assert blocked_tool_types(payload) == {"file_search", "web_search_preview"}


def test_upstream_url_does_not_duplicate_v1() -> None:
    assert (
        build_upstream_url("https://api.example/v1", "/v1/responses", {"region": "sg"})
        == "https://api.example/v1/responses?region=sg"
    )
    assert (
        build_upstream_url("https://api.example", "/v1/responses", {})
        == "https://api.example/v1/responses"
    )
