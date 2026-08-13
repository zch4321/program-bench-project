from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from typing import IO


@dataclass
class DockerCommandError(RuntimeError):
    args_list: list[str]
    returncode: int
    output: str

    def __str__(self) -> str:
        command = " ".join(self.args_list[:4])
        detail = self.output.strip()[-2000:]
        return f"Docker command failed ({self.returncode}): {command}\n{detail}"


class DockerClient:
    def __init__(self, executable: str = "docker") -> None:
        self.executable = executable

    def run(
        self,
        args: Sequence[str],
        *,
        check: bool = True,
        input_text: str | None = None,
        timeout: int | None = None,
    ) -> subprocess.CompletedProcess[str]:
        command = [self.executable, *args]
        result = subprocess.run(
            command,
            check=False,
            input=input_text,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=timeout,
        )
        if check and result.returncode:
            raise DockerCommandError(command, result.returncode, result.stdout)
        return result

    def popen(
        self,
        args: Sequence[str],
        *,
        stdin: int | IO[str] | None = None,
        stdout: int | IO[str] | None = None,
        stderr: int | IO[str] | None = None,
    ) -> subprocess.Popen[str]:
        return subprocess.Popen(
            [self.executable, *args],
            text=True,
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
        )

    def image_exists(self, image: str) -> bool:
        return self.run(["image", "inspect", image], check=False).returncode == 0

    def image_id(self, image: str) -> str:
        return self.run(
            ["image", "inspect", "--format", "{{.Id}}", image]
        ).stdout.strip()

    def container_exists(self, container: str) -> bool:
        return (
            self.run(["container", "inspect", container], check=False).returncode == 0
        )

    def network_exists(self, network: str) -> bool:
        return self.run(["network", "inspect", network], check=False).returncode == 0

    def info(self) -> dict:
        output = self.run(["info", "--format", "{{json .}}"], timeout=30).stdout
        return json.loads(output)
