from __future__ import annotations

import os
import sys
from collections.abc import Sequence


def docker_command(
    args: Sequence[str], *, memory: str, executable: str = "docker"
) -> list[str]:
    if args and args[0] == "run" and memory:
        return [
            executable,
            "run",
            "--memory",
            memory,
            "--memory-swap",
            memory,
            *args[1:],
        ]
    return [executable, *args]


def main() -> None:
    memory = os.environ.get("PB_EVAL_DOCKER_MEMORY", "").strip()
    executable = os.environ.get("PB_EVAL_DOCKER_REAL_EXECUTABLE", "docker").strip()
    executable = executable or "docker"
    os.execvp(
        executable,
        docker_command(sys.argv[1:], memory=memory, executable=executable),
    )


if __name__ == "__main__":
    main()
