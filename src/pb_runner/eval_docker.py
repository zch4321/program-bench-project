from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Sequence
from typing import BinaryIO


def _disable_pytest_reruns(args: Sequence[str]) -> list[str]:
    """Override ProgramBench's test reruns when the plugin is active."""
    rewritten = list(args)
    if not rewritten or rewritten[0] != "exec":
        return rewritten

    command = rewritten[-1]
    if "./eval/run.sh" not in command or "--force-reruns" in command:
        return rewritten

    reruns = re.search(r"(?<!\S)--reruns(?:=\d+|\s+\d+)(?!\S)", command)
    if reruns is not None:
        rewritten[-1] = (
            f"{command[:reruns.end()]} --force-reruns=0{command[reruns.end():]}"
        )
    return rewritten


def docker_command(
    args: Sequence[str], *, memory: str, executable: str = "docker"
) -> list[str]:
    rewritten = _disable_pytest_reruns(args)
    if rewritten and rewritten[0] == "run" and memory:
        return [
            executable,
            "run",
            "--memory",
            memory,
            "--memory-swap",
            memory,
            *rewritten[1:],
        ]
    return [executable, *rewritten]


def live_operation(args: Sequence[str]) -> tuple[str, str] | None:
    if not args:
        return None
    if args[0] == "run":
        target = "container"
        if "--name" in args:
            index = args.index("--name")
            if index + 1 < len(args):
                target = args[index + 1]
        return "container start", target
    if args[0] == "commit":
        return "container snapshot", args[-1]
    if args[0] != "exec":
        return None

    command = args[-1]
    target = "container"
    if "bash" in args:
        index = args.index("bash")
        if index > 0:
            target = args[index - 1][:12]
    if "./compile.sh" in command:
        return "compile", target
    if "pytest-rerunfailures" in command:
        return "test setup", target
    if "./eval/run.sh" in command:
        return "tests", target
    return None


def _pump(source: BinaryIO, captured: BinaryIO, live: BinaryIO | None) -> None:
    while chunk := source.read(8192):
        captured.write(chunk)
        captured.flush()
        if live is not None:
            try:
                live.write(chunk)
                live.flush()
            except (BrokenPipeError, OSError):
                live = None


def _set_parent_death_signal() -> None:
    if sys.platform != "linux":
        return
    import ctypes

    ctypes.CDLL(None).prctl(1, signal.SIGTERM)


def run_streaming(
    command: Sequence[str],
    *,
    operation: tuple[str, str],
    captured_stdout: BinaryIO,
    captured_stderr: BinaryIO,
    live_stdout: BinaryIO | None,
    live_stderr: BinaryIO | None,
) -> int:
    stage, target = operation
    prefix = f"[pb eval:{stage} {target}]"
    status_stream = live_stderr or live_stdout
    if status_stream is not None:
        status_stream.write(f"\n{prefix} started\n".encode())
        status_stream.flush()

    started = time.monotonic()
    process = subprocess.Popen(
        list(command),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        # This wrapper is still single-threaded here; pump threads start below.
        preexec_fn=(  # noqa: PLW1509
            _set_parent_death_signal if sys.platform == "linux" else None
        ),
    )
    assert process.stdout is not None
    assert process.stderr is not None
    pumps = [
        threading.Thread(
            target=_pump,
            args=(process.stdout, captured_stdout, live_stdout),
            daemon=True,
        ),
        threading.Thread(
            target=_pump,
            args=(process.stderr, captured_stderr, live_stderr),
            daemon=True,
        ),
    ]
    for pump in pumps:
        pump.start()
    returncode = process.wait()
    for pump in pumps:
        pump.join()

    if status_stream is not None:
        elapsed = time.monotonic() - started
        status_stream.write(
            f"\n{prefix} finished (exit {returncode}, {elapsed:.1f}s)\n".encode()
        )
        status_stream.flush()
    return returncode


def _parent_stream(fd: int) -> BinaryIO | None:
    try:
        return open(f"/proc/{os.getppid()}/fd/{fd}", "wb", buffering=0)
    except OSError:
        return None


def main() -> None:
    args = sys.argv[1:]
    memory = os.environ.get("PB_EVAL_DOCKER_MEMORY", "").strip()
    executable = os.environ.get("PB_EVAL_DOCKER_REAL_EXECUTABLE", "docker").strip()
    executable = executable or "docker"
    command = docker_command(args, memory=memory, executable=executable)
    live_enabled = os.environ.get("PB_EVAL_LIVE", "1").strip().lower() not in {
        "0",
        "false",
        "no",
        "off",
    }
    operation = live_operation(args) if live_enabled else None
    if operation is None:
        os.execvp(executable, command)

    live_stdout = _parent_stream(1)
    live_stderr = _parent_stream(2)
    if live_stdout is None and live_stderr is None:
        os.execvp(executable, command)
    try:
        raise SystemExit(
            run_streaming(
                command,
                operation=operation,
                captured_stdout=sys.stdout.buffer,
                captured_stderr=sys.stderr.buffer,
                live_stdout=live_stdout,
                live_stderr=live_stderr,
            )
        )
    finally:
        if live_stdout is not None:
            live_stdout.close()
        if live_stderr is not None:
            live_stderr.close()


if __name__ == "__main__":
    main()
