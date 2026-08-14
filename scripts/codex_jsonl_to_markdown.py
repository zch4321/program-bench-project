#!/usr/bin/env python3
"""Convert a `codex exec --json` event stream into a readable Markdown trace."""

from __future__ import annotations

import argparse
import html
import json
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_USAGE_ORDER = (
    "input_tokens",
    "cached_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
)
_FAILED_STATUSES = {"failed", "error", "cancelled", "canceled"}
_NARRATIVE_ITEM_TYPES = {"agent_message", "reasoning"}


class RolloutParseError(ValueError):
    """Raised when strict parsing encounters an invalid JSONL record."""


@dataclass
class ToolCall:
    item_id: str
    item_type: str
    label: str
    summary: str = ""
    status: str = "incomplete"
    exit_code: int | None = None
    error: str = ""

    def update(self, item: Mapping[str, Any], event_type: str) -> None:
        self.label = _tool_label(self.item_type, item)
        self.summary = _tool_summary(self.item_type, item) or self.summary
        exit_code = item.get("exit_code")
        if isinstance(exit_code, int):
            self.exit_code = exit_code
        self.error = _error_text(item.get("error")) or self.error

        raw_status = str(item.get("status", "")).lower()
        failed = (
            raw_status in _FAILED_STATUSES
            or bool(self.error)
            or (self.exit_code is not None and self.exit_code != 0)
        )
        if failed:
            self.status = "failed"
        elif event_type == "item.completed" or raw_status == "completed":
            self.status = "completed"
        else:
            self.status = "incomplete"


@dataclass
class TimelineBlock:
    kind: str = "preamble"
    text: str = ""
    tools: list[ToolCall] = field(default_factory=list)


@dataclass
class Rollout:
    source_name: str
    thread_id: str = ""
    event_count: int = 0
    blocks: list[TimelineBlock] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _compact(value: Any, limit: int = 180) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False, sort_keys=True)
    value = " ".join(value.split())
    if len(value) <= limit:
        return value
    return value[: limit - 1].rstrip() + "…"


def _error_text(value: Any) -> str:
    if isinstance(value, str):
        return _compact(value, 500)
    if isinstance(value, Mapping):
        for key in ("message", "error", "detail"):
            if value.get(key):
                return _compact(value[key], 500)
        return _compact(value, 500)
    return ""


def _item_text(item: Mapping[str, Any]) -> str:
    for key in ("text", "message", "summary"):
        value = item.get(key)
        if isinstance(value, str):
            return value.strip()
        if isinstance(value, list):
            parts: list[str] = []
            for entry in value:
                if isinstance(entry, str):
                    parts.append(entry)
                elif isinstance(entry, Mapping) and isinstance(entry.get("text"), str):
                    parts.append(entry["text"])
            if parts:
                return "\n\n".join(parts).strip()
    return ""


def _tool_label(item_type: str, item: Mapping[str, Any]) -> str:
    if item_type == "command_execution":
        return "Shell"
    if item_type == "file_change":
        return "File changes"
    if item_type == "mcp_tool_call":
        server = str(item.get("server", "")).strip()
        tool = str(item.get("tool") or item.get("name") or "").strip()
        qualified = "/".join(part for part in (server, tool) if part)
        return f"MCP · {qualified}" if qualified else "MCP tool"
    if item_type == "web_search":
        return "Web search"
    if item_type in {"plan_update", "todo_list"}:
        return "Plan update"
    if item_type in {"tool_call", "custom_tool_call", "dynamic_tool_call"}:
        name = str(item.get("tool") or item.get("name") or "").strip()
        return name or item_type.replace("_", " ").title()
    return item_type.replace("_", " ").title()


def _tool_summary(item_type: str, item: Mapping[str, Any]) -> str:
    if item_type == "command_execution":
        return _compact(item.get("command"))
    if item_type == "file_change":
        changes = item.get("changes")
        if isinstance(changes, list):
            rendered: list[str] = []
            for change in changes[:5]:
                if not isinstance(change, Mapping):
                    continue
                path = str(change.get("path", "")).strip()
                kind = str(change.get("kind", "")).strip()
                rendered.append(" ".join(part for part in (kind, path) if part))
            if rendered:
                suffix = f" (+{len(changes) - 5} more)" if len(changes) > 5 else ""
                return _compact(", ".join(rendered) + suffix)
    if item_type == "web_search":
        return _compact(item.get("query"))
    if item_type in {"plan_update", "todo_list"}:
        items = item.get("items")
        if isinstance(items, list):
            return f"{len(items)} plan item(s)"
    for key in ("description", "title", "name"):
        if item.get(key):
            return _compact(item[key])
    return ""


def _event_error(event: Mapping[str, Any]) -> str:
    for key in ("error", "message", "detail"):
        if event.get(key):
            return _error_text(event[key]) or _compact(event[key], 500)
    return "Unknown error"


def parse_lines(
    lines: Iterable[str],
    *,
    source_name: str = "rollout.codex.jsonl",
    include_reasoning: bool = False,
    strict: bool = False,
) -> Rollout:
    rollout = Rollout(source_name=source_name)
    current = TimelineBlock()
    calls_by_id: dict[str, ToolCall] = {}

    def finish_current() -> None:
        nonlocal current
        if current.text or current.tools:
            rollout.blocks.append(current)
        current = TimelineBlock()

    def start_narrative(kind: str, text: str) -> None:
        nonlocal current
        finish_current()
        current = TimelineBlock(kind=kind, text=text)

    for line_number, raw_line in enumerate(lines, start=1):
        if not raw_line.strip():
            continue
        try:
            event = json.loads(raw_line)
        except json.JSONDecodeError as exc:
            warning = f"line {line_number}: invalid JSON ({exc.msg})"
            if strict:
                raise RolloutParseError(warning) from exc
            rollout.warnings.append(warning)
            continue
        if not isinstance(event, Mapping):
            warning = f"line {line_number}: expected a JSON object"
            if strict:
                raise RolloutParseError(warning)
            rollout.warnings.append(warning)
            continue

        rollout.event_count += 1
        event_type = str(event.get("type", ""))
        if event_type == "thread.started" and not rollout.thread_id:
            rollout.thread_id = str(event.get("thread_id", ""))

        usage = event.get("usage")
        if event_type in {"turn.completed", "turn.failed"} and isinstance(
            usage, Mapping
        ):
            for key, value in usage.items():
                if isinstance(value, int) and value >= 0:
                    rollout.usage[str(key)] = rollout.usage.get(str(key), 0) + value

        if event_type in {"error", "turn.failed"}:
            message = _event_error(event)
            if message not in rollout.errors:
                rollout.errors.append(message)

        if not event_type.startswith("item."):
            continue
        item = event.get("item")
        if not isinstance(item, Mapping):
            continue
        item_type = str(item.get("type", "unknown_item"))

        if item_type == "agent_message" and event_type == "item.completed":
            start_narrative("message", _item_text(item))
            continue
        if item_type == "reasoning" and event_type == "item.completed":
            if include_reasoning:
                start_narrative("reasoning", _item_text(item))
            continue
        if item_type in _NARRATIVE_ITEM_TYPES:
            continue

        raw_id = item.get("id")
        item_id = str(raw_id) if raw_id is not None else f"line-{line_number}"
        call = calls_by_id.get(item_id)
        if call is None:
            call = ToolCall(
                item_id=item_id,
                item_type=item_type,
                label=_tool_label(item_type, item),
            )
            calls_by_id[item_id] = call
            current.tools.append(call)
        call.update(item, event_type)

    finish_current()
    return rollout


def parse_rollout(
    path: Path, *, include_reasoning: bool = False, strict: bool = False
) -> Rollout:
    with path.open(encoding="utf-8", errors="replace") as handle:
        return parse_lines(
            handle,
            source_name=path.name,
            include_reasoning=include_reasoning,
            strict=strict,
        )


def _table_cell(value: str) -> str:
    return value.replace("|", "\\|").replace("\n", " ")


def _render_tools(tools: list[ToolCall], *, details: bool) -> list[str]:
    grouped: dict[str, dict[str, int]] = {}
    for call in tools:
        counts = grouped.setdefault(
            call.label, {"calls": 0, "failed": 0, "incomplete": 0}
        )
        counts["calls"] += 1
        if call.status == "failed":
            counts["failed"] += 1
        elif call.status == "incomplete":
            counts["incomplete"] += 1

    lines = [
        f"#### Tool calls ({len(tools)})",
        "",
        "| Tool | Calls | Failed | Incomplete |",
        "| --- | ---: | ---: | ---: |",
    ]
    for label, counts in grouped.items():
        lines.append(
            f"| {_table_cell(label)} | {counts['calls']} | "
            f"{counts['failed']} | {counts['incomplete']} |"
        )

    if details:
        lines.extend(["", "<details>", "<summary>Tool details</summary>", ""])
        for index, call in enumerate(tools, start=1):
            status = call.status
            if call.exit_code is not None:
                status += f", exit {call.exit_code}"
            detail = f" — <code>{html.escape(call.summary)}</code>" if call.summary else ""
            if call.error:
                detail += f" — {html.escape(call.error)}"
            lines.append(
                f"{index}. **{html.escape(call.label)}** ({status}){detail}"
            )
        lines.extend(["", "</details>"])
    return lines


def render_markdown(
    rollout: Rollout, *, details: bool = False, title: str = "Codex rollout"
) -> str:
    lines = [f"# {title}", "", f"- Source: <code>{html.escape(rollout.source_name)}</code>"]
    if rollout.thread_id:
        lines.append(f"- Thread: <code>{html.escape(rollout.thread_id)}</code>")
    lines.append(f"- Parsed events: {rollout.event_count}")
    if rollout.warnings:
        lines.append(f"- Parse warnings: {len(rollout.warnings)}")

    lines.extend(["", "## Timeline"])
    if not rollout.blocks:
        lines.extend(["", "_No messages or tool calls found._"])

    message_number = 0
    reasoning_number = 0
    for block in rollout.blocks:
        if block.kind == "message":
            message_number += 1
            heading = f"Message {message_number}"
        elif block.kind == "reasoning":
            reasoning_number += 1
            heading = f"Reasoning summary {reasoning_number}"
        else:
            heading = "Before first message"
        lines.extend(["", f"### {heading}", ""])
        if block.text:
            lines.append(block.text)
        elif block.kind != "preamble":
            lines.append("_Empty message._")
        if block.tools:
            lines.extend(["", *_render_tools(block.tools, details=details)])

    if rollout.usage:
        ordered_keys = [key for key in _USAGE_ORDER if key in rollout.usage]
        ordered_keys.extend(sorted(set(rollout.usage) - set(ordered_keys)))
        lines.extend(
            [
                "",
                "## Token usage",
                "",
                "| Metric | Tokens |",
                "| --- | ---: |",
            ]
        )
        for key in ordered_keys:
            label = key.replace("_", " ").title()
            lines.append(f"| {label} | {rollout.usage[key]:,} |")

    if rollout.errors:
        lines.extend(["", "## Errors", ""])
        lines.extend(f"- {html.escape(error)}" for error in rollout.errors)

    if rollout.warnings:
        lines.extend(["", "## Parse warnings", ""])
        lines.extend(f"- {html.escape(warning)}" for warning in rollout.warnings)

    return "\n".join(lines).rstrip() + "\n"


def default_output_path(source: Path) -> Path:
    suffix = ".codex.jsonl"
    if source.name.endswith(suffix):
        name = source.name[: -len(suffix)] + ".rollout.md"
    elif source.suffix == ".jsonl":
        name = source.stem + ".md"
    else:
        name = source.name + ".md"
    return source.with_name(name)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Convert a Codex CLI --json JSONL stream to Markdown."
    )
    parser.add_argument("input", type=Path, help="Input .codex.jsonl file")
    parser.add_argument(
        "-o",
        "--output",
        help="Output Markdown path; defaults beside the input. Use '-' for stdout.",
    )
    parser.add_argument(
        "--details",
        action="store_true",
        help="Include compact per-call details below each tool summary",
    )
    parser.add_argument(
        "--include-reasoning",
        action="store_true",
        help="Include reasoning-summary items when present",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Fail instead of skipping malformed JSONL records",
    )
    parser.add_argument("--title", default="Codex rollout", help="Markdown H1 title")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.input.is_file():
        parser.error(f"input file not found: {args.input}")
    try:
        rollout = parse_rollout(
            args.input,
            include_reasoning=args.include_reasoning,
            strict=args.strict,
        )
    except (OSError, RolloutParseError) as exc:
        parser.error(str(exc))
    markdown = render_markdown(rollout, details=args.details, title=args.title)

    if args.output == "-":
        sys.stdout.write(markdown)
        return 0
    output = Path(args.output) if args.output else default_output_path(args.input)
    try:
        if output.resolve() == args.input.resolve():
            parser.error("output path must differ from the input path")
        output.write_text(markdown, encoding="utf-8")
    except OSError as exc:
        parser.error(str(exc))
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
