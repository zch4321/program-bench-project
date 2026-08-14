from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

_SCRIPT_PATH = (
    Path(__file__).resolve().parents[1] / "scripts" / "codex_jsonl_to_markdown.py"
)
_SPEC = importlib.util.spec_from_file_location("codex_jsonl_to_markdown", _SCRIPT_PATH)
assert _SPEC is not None and _SPEC.loader is not None
_MODULE = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _MODULE
_SPEC.loader.exec_module(_MODULE)

RolloutParseError = _MODULE.RolloutParseError
default_output_path = _MODULE.default_output_path
main = _MODULE.main
parse_lines = _MODULE.parse_lines
render_markdown = _MODULE.render_markdown


def _jsonl(events: list[dict]) -> list[str]:
    return [json.dumps(event) + "\n" for event in events]


def test_render_groups_tools_between_agent_messages() -> None:
    rollout = parse_lines(
        _jsonl(
            [
                {"type": "thread.started", "thread_id": "thread-123"},
                {"type": "turn.started"},
                {
                    "type": "item.completed",
                    "item": {
                        "id": "message-1",
                        "type": "agent_message",
                        "text": "I will inspect the repository.",
                    },
                },
                {
                    "type": "item.started",
                    "item": {
                        "id": "command-1",
                        "type": "command_execution",
                        "command": "bash -lc 'ls -la'",
                        "status": "in_progress",
                    },
                },
                {
                    "type": "item.completed",
                    "item": {
                        "id": "command-1",
                        "type": "command_execution",
                        "command": "bash -lc 'ls -la'",
                        "exit_code": 0,
                        "status": "completed",
                    },
                },
                {
                    "type": "item.completed",
                    "item": {
                        "id": "change-1",
                        "type": "file_change",
                        "changes": [{"path": "src/main.py", "kind": "update"}],
                        "status": "completed",
                    },
                },
                {
                    "type": "item.completed",
                    "item": {
                        "id": "message-2",
                        "type": "agent_message",
                        "text": "The implementation is complete.",
                    },
                },
                {
                    "type": "item.completed",
                    "item": {
                        "id": "mcp-1",
                        "type": "mcp_tool_call",
                        "server": "filesystem",
                        "tool": "read_file",
                        "status": "failed",
                        "error": {"message": "not found"},
                    },
                },
                {
                    "type": "turn.completed",
                    "usage": {
                        "input_tokens": 1200,
                        "cached_input_tokens": 1000,
                        "output_tokens": 300,
                    },
                },
            ]
        ),
        source_name="sample.codex.jsonl",
    )

    markdown = render_markdown(rollout, details=True)

    assert "### Message 1" in markdown
    assert "I will inspect the repository." in markdown
    assert "| Shell | 1 | 0 | 0 |" in markdown
    assert "| File changes | 1 | 0 | 0 |" in markdown
    assert "### Message 2" in markdown
    assert "| MCP · filesystem/read_file | 1 | 1 | 0 |" in markdown
    assert "bash -lc &#x27;ls -la&#x27;" in markdown
    assert "| Input Tokens | 1,200 |" in markdown
    assert markdown.count("Shell | 1") == 1


def test_parser_keeps_incomplete_calls_and_can_be_strict(tmp_path: Path) -> None:
    lines = [
        '{"type":"item.started","item":{"id":"cmd","type":"command_execution","command":"pwd"}}\n',
        "not-json\n",
    ]
    rollout = parse_lines(lines)
    markdown = render_markdown(rollout)

    assert "### Before first message" in markdown
    assert "| Shell | 1 | 0 | 1 |" in markdown
    assert "line 2: invalid JSON" in markdown
    with pytest.raises(RolloutParseError, match="line 2"):
        parse_lines(lines, strict=True)

    source = tmp_path / "case.codex.jsonl"
    source.write_text("".join(lines))
    assert default_output_path(source) == tmp_path / "case.rollout.md"
    assert main([str(source)]) == 0
    assert (tmp_path / "case.rollout.md").is_file()
