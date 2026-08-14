from __future__ import annotations

import concurrent.futures
import contextlib
import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from programbench.utils.instance_filters import filter_instances
from programbench.utils.load_data import load_all_instances

from pb_runner.config import ModelProfile, RuntimeConfig
from pb_runner.docker_cli import DockerClient

_PRINT_LOCK = threading.Lock()
_CODEX_HOME = "/tmp/pb-codex-home"


def _print(message: str) -> None:
    with _PRINT_LOCK:
        print(message, flush=True)


def _safe_name(value: str, limit: int = 48) -> str:
    normalized = re.sub(r"[^a-zA-Z0-9_.-]+", "-", value).strip("-.").lower()
    return (normalized or "run")[:limit]


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")


def _toml_literal(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, list):
        return f"[{', '.join(_toml_literal(item) for item in value)}]"
    if isinstance(value, dict):
        pairs = (
            f"{json.dumps(str(key))} = {_toml_literal(item)}"
            for key, item in value.items()
        )
        return f"{{ {', '.join(pairs)} }}"
    raise TypeError(f"Unsupported TOML value: {type(value).__name__}")


def _chatgpt_permission_configs() -> dict[str, Any]:
    return {
        "default_permissions": "pb_benchmark",
        "projects": {"/workspace": {"trust_level": "untrusted"}},
        "permissions.pb_benchmark": {
            "extends": ":workspace",
            "filesystem": {_CODEX_HOME: "deny"},
            "network": {"enabled": False},
        },
        "allow_login_shell": False,
    }


def instance_image(instance_id: str, tag: str, image_org: str = "programbench") -> str:
    return f"{image_org.rstrip('/')}/{instance_id.replace('__', '_1776_')}:{tag}"


def select_instances(
    *,
    instance_ids: Iterable[str] = (),
    filter_spec: str = "",
    slice_spec: str = "",
    shuffle: bool = False,
) -> list[dict]:
    instances = [
        instance
        for instance in load_all_instances(include_tests=False)
        if not instance["instance_id"].startswith("testorg__")
    ]
    requested = set(instance_ids)
    if requested:
        known = {instance["instance_id"] for instance in instances}
        if missing := sorted(requested - known):
            raise ValueError(f"Unknown ProgramBench instance(s): {', '.join(missing)}")
        instances = [
            instance for instance in instances if instance["instance_id"] in requested
        ]
    return filter_instances(
        instances,
        filter_spec=filter_spec,
        slice_spec=slice_spec,
        shuffle=shuffle,
    )


@dataclass(frozen=True)
class InferenceOptions:
    workers: int = 1
    redo: bool = False
    keep_containers: bool = False


@dataclass
class InstanceResult:
    instance_id: str
    status: str
    returncode: int | None = None
    timed_out: bool = False
    error: str | None = None
    output_dir: str | None = None


def _prepare_instance_dir(run_dir: Path, instance_id: str, redo: bool) -> Path | None:
    instance_dir = run_dir / instance_id
    if (instance_dir / "submission.tar.gz").exists() and not redo:
        return None
    if instance_dir.exists() and any(instance_dir.iterdir()):
        backup = run_dir / f"{instance_id}.previous-{int(time.time())}"
        instance_dir.rename(backup)
    instance_dir.mkdir(parents=True, exist_ok=True)
    return instance_dir


def _build_task_image(
    docker: DockerClient,
    runtime: RuntimeConfig,
    instance_id: str,
) -> tuple[str, str]:
    source_image = instance_image(
        instance_id, runtime.task_image_tag, runtime.task_image_org
    )
    docker.run(["pull", "--platform", "linux/amd64", source_image], timeout=1800)
    if not docker.image_exists(runtime.codex_asset_image):
        raise RuntimeError(
            f"Codex asset image '{runtime.codex_asset_image}' is missing. Run ./pb setup first."
        )
    identity = (
        f"{docker.image_id(source_image)}:{docker.image_id(runtime.codex_asset_image)}"
    )
    task_image = (
        f"programbench-codex-task:{hashlib.sha256(identity.encode()).hexdigest()[:16]}"
    )
    if not docker.image_exists(task_image):
        docker.run(
            [
                "build",
                "--platform",
                "linux/amd64",
                "--build-arg",
                f"TASK_IMAGE={source_image}",
                "--build-arg",
                f"CODEX_ASSET_IMAGE={runtime.codex_asset_image}",
                "--label",
                f"programbench.instance={instance_id}",
                "--file",
                str(runtime.task_dockerfile),
                "--tag",
                task_image,
                str(runtime.task_dockerfile.parent),
            ],
            timeout=1800,
        )
    return source_image, task_image


def _proxy_env_file(profile: ModelProfile, proxy_token: str) -> Path:
    values = {
        "PB_PROXY_TOKEN": proxy_token,
        "UPSTREAM_BASE_URL": profile.base_url,
        "UPSTREAM_API_KEY": profile.api_key,
        "UPSTREAM_AUTH_HEADER": profile.auth_header,
        "UPSTREAM_AUTH_SCHEME": profile.auth_scheme,
        "UPSTREAM_HEADERS_JSON": json.dumps(profile.headers, separators=(",", ":")),
        "UPSTREAM_QUERY_JSON": json.dumps(profile.query_params, separators=(",", ":")),
    }
    if any("\n" in value or "\r" in value for value in values.values()):
        raise ValueError("Proxy environment values must not contain newlines")
    with tempfile.NamedTemporaryFile(
        "w", prefix="pb-proxy-", suffix=".env", delete=False
    ) as handle:
        os.chmod(handle.name, 0o600)
        for key, value in values.items():
            handle.write(f"{key}={value}\n")
    return Path(handle.name)


def _start_proxy(
    docker: DockerClient,
    runtime: RuntimeConfig,
    profile: ModelProfile,
    proxy_name: str,
    network_name: str,
    proxy_token: str,
) -> None:
    if not docker.image_exists(runtime.proxy_image):
        raise RuntimeError(
            f"Proxy image '{runtime.proxy_image}' is missing. Run ./pb setup first."
        )
    env_file = _proxy_env_file(profile, proxy_token)
    try:
        docker.run(
            [
                "run",
                "--detach",
                "--name",
                proxy_name,
                "--network",
                "bridge",
                "--env-file",
                str(env_file),
                "--read-only",
                "--tmpfs",
                "/tmp:rw,noexec,nosuid,size=64m",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--pids-limit",
                "128",
                "--memory",
                "512m",
                runtime.proxy_image,
            ]
        )
    finally:
        env_file.unlink(missing_ok=True)
    docker.run(
        ["network", "connect", "--alias", "model-proxy", network_name, proxy_name]
    )
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        result = docker.run(
            [
                "exec",
                proxy_name,
                "python",
                "-c",
                (
                    "import urllib.request; "
                    "urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=1).read()"
                ),
            ],
            check=False,
            timeout=5,
        )
        if result.returncode == 0:
            return
        time.sleep(0.5)
    raise RuntimeError(f"Responses proxy {proxy_name} did not become healthy")


def _start_task(
    docker: DockerClient,
    runtime: RuntimeConfig,
    task_image: str,
    task_name: str,
    network_name: str,
    chatgpt_auth_volume: str | None = None,
) -> None:
    run_args = [
        "run",
        "--detach",
        "--name",
        task_name,
        "--network",
        network_name,
        "--user",
        "agent",
        "--workdir",
        "/workspace",
        "--cpus",
        str(runtime.docker_cpus),
        "--memory",
        runtime.docker_memory,
        "--memory-swap",
        runtime.docker_memory,
        "--cap-drop",
        "SYS_PTRACE",
    ]
    if chatgpt_auth_volume:
        run_args.extend(
            [
                "--cap-add",
                "SYS_ADMIN",
                "--cap-add",
                "SYS_CHROOT",
                "--cap-add",
                "SETUID",
                "--cap-add",
                "SETGID",
                "--security-opt",
                "seccomp=unconfined",
                "--security-opt",
                "apparmor=unconfined",
                "--mount",
                f"type=volume,source={chatgpt_auth_volume},target={_CODEX_HOME}",
            ]
        )
    else:
        run_args.extend(["--security-opt", "no-new-privileges"])
    run_args.extend(
        [
            "--entrypoint",
            "/bin/sh",
            task_image,
            "-c",
            "while :; do sleep 3600; done",
        ]
    )
    docker.run(run_args)
    docker.run(
        [
            "exec",
            "--user",
            "agent",
            task_name,
            "mkdir",
            "-p",
            _CODEX_HOME,
        ]
    )
    if chatgpt_auth_volume:
        docker.run(
            ["exec", "--user", "root", task_name, "chown", "-R", "agent", _CODEX_HOME]
        )
        docker.run(["exec", "--user", "root", task_name, "chmod", "700", _CODEX_HOME])
        docker.run(
            [
                "exec",
                "--user",
                "root",
                task_name,
                "chmod",
                "600",
                f"{_CODEX_HOME}/auth.json",
            ]
        )
        docker.run(
            [
                "exec",
                "--user",
                "agent",
                task_name,
                "test",
                "-s",
                f"{_CODEX_HOME}/auth.json",
            ]
        )
        _verify_chatgpt_sandbox(docker, task_name)
        # The Codex parent process needs OpenAI access. Model-generated commands
        # remain offline under the permission profile assembled below.
        docker.run(["network", "connect", "bridge", task_name])
    docker.run(
        [
            "exec",
            "--user",
            "agent",
            task_name,
            "git",
            "config",
            "user.name",
            "ProgramBench Codex",
        ],
        check=False,
    )
    docker.run(
        [
            "exec",
            "--user",
            "agent",
            task_name,
            "git",
            "config",
            "user.email",
            "programbench-codex@invalid.local",
        ],
        check=False,
    )


def _chatgpt_sandbox_args(task_name: str, command: list[str]) -> list[str]:
    args = [
        "exec",
        "--user",
        "agent",
        "--workdir",
        "/workspace",
        "--env",
        "CODEX_HOME=/tmp/pb-sandbox-probe-home",
        task_name,
        "/opt/codex/vendor/bin/codex",
        "sandbox",
        "--cd",
        "/workspace",
        "--permission-profile",
        "pb_benchmark",
    ]
    for key, value in _chatgpt_permission_configs().items():
        args.extend(["--config", f"{key}={_toml_literal(value)}"])
    args.extend(["--", *command])
    return args


def _verify_chatgpt_sandbox(docker: DockerClient, task_name: str) -> None:
    probe = "/workspace/.pb-sandbox-probe"
    docker.run(
        [
            "exec",
            "--user",
            "agent",
            task_name,
            "mkdir",
            "-p",
            "/tmp/pb-sandbox-probe-home",
        ]
    )
    try:
        docker.run(
            _chatgpt_sandbox_args(
                task_name, ["/usr/bin/test", "!", "-r", f"{_CODEX_HOME}/auth.json"]
            ),
            timeout=30,
        )
        docker.run(
            _chatgpt_sandbox_args(task_name, ["/usr/bin/touch", probe]),
            timeout=30,
        )
        docker.run(["exec", "--user", "agent", task_name, "/usr/bin/test", "-f", probe])
    except Exception as exc:
        raise RuntimeError(
            "Codex sandbox preflight failed; refusing to expose the OpenAI login "
            "to an unsandboxed benchmark task"
        ) from exc
    finally:
        docker.run(
            ["exec", "--user", "agent", task_name, "/usr/bin/unlink", probe],
            check=False,
        )


def codex_exec_args(
    task_name: str, profile: ModelProfile, proxy_token: str
) -> list[str]:
    configs: dict[str, Any] = {
        "web_search": "disabled",
        "agents.enabled": False,
        "analytics.enabled": False,
        "feedback.enabled": False,
        "check_for_update_on_startup": False,
        "history.persistence": "none",
        "shell_environment_policy.inherit": "core",
        "shell_environment_policy.ignore_default_excludes": False,
    }
    if profile.auth_mode == "api_key":
        configs.update(
            {
                "model_provider": "programbench_proxy",
                "model_providers.programbench_proxy.name": "ProgramBench Responses proxy",
                "model_providers.programbench_proxy.base_url": "http://model-proxy:8080/v1",
                "model_providers.programbench_proxy.env_key": "PB_PROXY_TOKEN",
                "model_providers.programbench_proxy.wire_api": "responses",
                "model_providers.programbench_proxy.request_max_retries": 4,
                "model_providers.programbench_proxy.stream_max_retries": 5,
                "model_providers.programbench_proxy.stream_idle_timeout_ms": 900000,
            }
        )
    if profile.reasoning_effort:
        configs["model_reasoning_effort"] = profile.reasoning_effort
    if profile.reasoning_summary:
        configs["model_reasoning_summary"] = profile.reasoning_summary
    if profile.context_window:
        configs["model_context_window"] = profile.context_window
    if profile.supports_reasoning_summaries is not None:
        configs["model_supports_reasoning_summaries"] = (
            profile.supports_reasoning_summaries
        )
    if profile.service_tier:
        configs["service_tier"] = profile.service_tier
    configs.update(profile.codex_config)
    if profile.auth_mode == "chatgpt":
        # These settings are deliberately applied after user-supplied Codex
        # config. The profile loader also rejects older sandbox keys because
        # their mere presence would disable permission-profile enforcement.
        configs.update(
            {
                "approval_policy": "never",
                "cli_auth_credentials_store": "file",
                "forced_login_method": "chatgpt",
                "web_search": "disabled",
                "agents.enabled": False,
                **_chatgpt_permission_configs(),
            }
        )

    args = [
        "exec",
        "--interactive",
        "--user",
        "agent",
        "--workdir",
        "/workspace",
        "--env",
        f"CODEX_HOME={_CODEX_HOME}",
        "--env",
        "SSL_CERT_FILE=/opt/codex/ca-certificates.crt",
    ]
    if profile.auth_mode == "api_key":
        args.extend(["--env", f"PB_PROXY_TOKEN={proxy_token}"])
    args.extend(
        [
            task_name,
            "/opt/codex/vendor/bin/codex",
            "exec",
            "--strict-config",
            "--model",
            profile.model,
            "--cd",
            "/workspace",
            "--ephemeral",
            "--ignore-user-config",
            "--ignore-rules",
            "--skip-git-repo-check",
            "--json",
            "--color",
            "never",
            "--output-last-message",
            "/tmp/pb-final-message.txt",
        ]
    )
    if profile.auth_mode == "api_key":
        args.insert(
            args.index("--ephemeral"), "--dangerously-bypass-approvals-and-sandbox"
        )
    for key, value in configs.items():
        args.extend(["--config", f"{key}={_toml_literal(value)}"])
    args.append("-")
    return args


def _run_codex(
    docker: DockerClient,
    runtime: RuntimeConfig,
    task_name: str,
    profile: ModelProfile,
    proxy_token: str,
    prompt: str,
    instance_dir: Path,
) -> tuple[int | None, bool]:
    jsonl_path = instance_dir / f"{instance_dir.name}.codex.jsonl"
    stderr_path = instance_dir / f"{instance_dir.name}.codex.stderr.log"
    with jsonl_path.open("w") as stdout, stderr_path.open("w") as stderr:
        process = docker.popen(
            codex_exec_args(task_name, profile, proxy_token),
            stdin=subprocess.PIPE,
            stdout=stdout,
            stderr=stderr,
        )
        try:
            process.communicate(input=prompt, timeout=runtime.wall_time_seconds)
            return process.returncode, False
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            docker.run(["stop", "--time", "10", task_name], check=False, timeout=30)
            docker.run(["start", task_name], timeout=30)
            return None, True


def _copy_optional(docker: DockerClient, source: str, destination: Path) -> None:
    docker.run(["cp", source, str(destination)], check=False, timeout=300)


def _package_submission(
    docker: DockerClient, task_name: str, destination: Path
) -> None:
    result = docker.run(
        [
            "exec",
            "--user",
            "agent",
            task_name,
            "/bin/sh",
            "-c",
            (
                "tar --exclude='./executable' --exclude='./.git' --exclude='./.codex' "
                "-czf /tmp/pb-submission.tar.gz -C /workspace ."
            ),
        ],
        check=False,
        timeout=600,
    )
    if result.returncode:
        raise RuntimeError(f"Failed to package submission: {result.stdout[-2000:]}")
    docker.run(
        ["cp", f"{task_name}:/tmp/pb-submission.tar.gz", str(destination)], timeout=300
    )


def _summarize_jsonl(path: Path) -> dict[str, Any]:
    usage = {
        "input_tokens": 0,
        "cached_input_tokens": 0,
        "output_tokens": 0,
        "reasoning_output_tokens": 0,
    }
    final_message = ""
    errors: list[Any] = []
    if not path.exists():
        return {"usage": usage, "final_message": final_message, "errors": errors}
    for line in path.read_text(errors="replace").splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") == "turn.completed":
            for key in usage:
                usage[key] += int(event.get("usage", {}).get(key, 0) or 0)
        if (
            event.get("type") == "item.completed"
            and event.get("item", {}).get("type") == "agent_message"
        ):
            final_message = event["item"].get("text", final_message)
        if event.get("type") in {"error", "turn.failed"}:
            errors.append(event)
    return {"usage": usage, "final_message": final_message, "errors": errors}


def require_chatgpt_auth(runtime: RuntimeConfig) -> None:
    try:
        stat = runtime.openai_auth_path.stat()
    except FileNotFoundError as exc:
        raise ValueError(
            "OpenAI login is missing. Run './pb login', then verify it with "
            "'./pb login status'."
        ) from exc
    if not runtime.openai_auth_path.is_file() or stat.st_size == 0:
        raise ValueError(
            f"OpenAI login file is empty or invalid: {runtime.openai_auth_path}. "
            "Run './pb login' again."
        )
    try:
        auth = json.loads(runtime.openai_auth_path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(
            "OpenAI login file is not valid JSON. Run './pb login' again."
        ) from exc
    tokens = auth.get("tokens") if isinstance(auth, dict) else None
    if (
        not isinstance(auth, dict)
        or auth.get("auth_mode") != "chatgpt"
        or not isinstance(tokens, dict)
        or not tokens.get("refresh_token")
    ):
        raise ValueError(
            "OpenAI login is not a refreshable ChatGPT session. Run './pb logout', "
            "then './pb login'."
        )


@contextlib.contextmanager
def chatgpt_auth_lock(runtime: RuntimeConfig) -> Iterator[None]:
    lock_path = runtime.openai_auth_path.parent / ".pb-run.lock"
    try:
        with lock_path.open("a") as handle:
            os.chmod(lock_path, 0o600)
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError(
                    "This OpenAI login volume is already being used by another "
                    "ProgramBench inference run"
                ) from exc
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)
    except OSError as exc:
        raise ValueError(
            f"Cannot lock OpenAI login volume at {lock_path}: {exc}"
        ) from exc


def run_instance(
    instance: dict,
    run_dir: Path,
    profile: ModelProfile,
    runtime: RuntimeConfig,
    options: InferenceOptions,
) -> InstanceResult:
    instance_id = instance["instance_id"]
    instance_dir = _prepare_instance_dir(run_dir, instance_id, options.redo)
    if instance_dir is None:
        _print(f"[{instance_id}] skipped (submission already exists)")
        return InstanceResult(instance_id=instance_id, status="skipped")

    docker = DockerClient()
    suffix = secrets.token_hex(5)
    network_name = f"pb-int-{_safe_name(instance_id, 28)}-{suffix}"
    proxy_name = f"pb-proxy-{suffix}"
    task_name = f"pb-task-{suffix}"
    proxy_token = secrets.token_urlsafe(32)
    started_at = _utc_now()
    source_image = ""
    task_image = ""
    returncode: int | None = None
    timed_out = False
    status = "failed"
    error: str | None = None

    _print(f"[{instance_id}] preparing cleanroom")
    try:
        source_image, task_image = _build_task_image(docker, runtime, instance_id)
        docker.run(
            [
                "network",
                "create",
                "--internal",
                "--label",
                "programbench.codex=true",
                network_name,
            ]
        )
        if profile.auth_mode == "api_key":
            _start_proxy(
                docker, runtime, profile, proxy_name, network_name, proxy_token
            )
            _start_task(docker, runtime, task_image, task_name, network_name)
        else:
            _start_task(
                docker,
                runtime,
                task_image,
                task_name,
                network_name,
                chatgpt_auth_volume=runtime.openai_auth_volume,
            )
        _print(
            f"[{instance_id}] Codex running ({runtime.wall_time_seconds // 60} minute limit)"
        )
        returncode, timed_out = _run_codex(
            docker,
            runtime,
            task_name,
            profile,
            proxy_token,
            runtime.prompt_path.read_text(),
            instance_dir,
        )
        _copy_optional(
            docker, f"{task_name}:/tmp/pb-final-message.txt", instance_dir / "final.txt"
        )
        _package_submission(docker, task_name, instance_dir / "submission.tar.gz")
        summary = _summarize_jsonl(instance_dir / f"{instance_id}.codex.jsonl")
        if summary["final_message"] and not (instance_dir / "final.txt").exists():
            (instance_dir / "final.txt").write_text(summary["final_message"] + "\n")
        status = (
            "timed_out"
            if timed_out
            else ("completed" if returncode == 0 else "codex_failed")
        )
        _print(f"[{instance_id}] {status}; submission packaged")
    except Exception as exc:  # noqa: BLE001 - a failed instance must not abort the batch or skip cleanup
        error = f"{type(exc).__name__}: {exc}"
        _print(f"[{instance_id}] failed: {error}")
    finally:
        if docker.container_exists(proxy_name):
            logs = docker.run(["logs", proxy_name], check=False).stdout
            (instance_dir / "proxy.log").write_text(logs)
        metadata = {
            "instance_id": instance_id,
            "status": status,
            "error": error,
            "returncode": returncode,
            "timed_out": timed_out,
            "started_at": started_at,
            "finished_at": _utc_now(),
            "source_image": source_image,
            "task_image": task_image,
            "task_image_tag": runtime.task_image_tag,
            "profile": profile.redacted(),
            "codex_version": runtime.codex_version,
            "programbench_version": runtime.programbench_version,
            "resources": {
                "cpus": runtime.docker_cpus,
                "memory": runtime.docker_memory,
                "wall_time_seconds": runtime.wall_time_seconds,
            },
            "codex": _summarize_jsonl(instance_dir / f"{instance_id}.codex.jsonl"),
        }
        _write_json(instance_dir / "metadata.json", metadata)
        if not options.keep_containers:
            docker.run(["rm", "--force", task_name], check=False, timeout=60)
            docker.run(["rm", "--force", proxy_name], check=False, timeout=60)
            docker.run(["network", "rm", network_name], check=False, timeout=60)
        else:
            (instance_dir / "kept-containers.txt").write_text(
                f"task={task_name}\nproxy={proxy_name}\nnetwork={network_name}\n"
            )
    return InstanceResult(
        instance_id=instance_id,
        status=status,
        returncode=returncode,
        timed_out=timed_out,
        error=error,
        output_dir=str(instance_dir),
    )


def create_run_dir(
    runtime: RuntimeConfig,
    profile: ModelProfile,
    run_name: str | None,
    output: Path | None,
) -> Path:
    if output:
        run_dir = (
            output.resolve()
            if output.is_absolute()
            else (runtime.output_root / output).resolve()
        )
    else:
        default_name = f"{profile.name}-{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}"
        run_dir = runtime.output_root / _safe_name(run_name or default_name, 96)
    run_dir.mkdir(parents=True, exist_ok=True)
    return run_dir


def _prepare_run_manifest(
    run_dir: Path,
    instances: list[dict],
    profile: ModelProfile,
    runtime: RuntimeConfig,
) -> None:
    prompt_sha256 = hashlib.sha256(runtime.prompt_path.read_bytes()).hexdigest()
    runtime_metadata = {
        **asdict(runtime),
        "project_root": str(runtime.project_root),
        "output_root": str(runtime.output_root),
        "prompt_path": str(runtime.prompt_path),
        "task_dockerfile": str(runtime.task_dockerfile),
        "openai_auth_path": str(runtime.openai_auth_path),
    }
    manifest_path = run_dir / "run.json"
    instance_ids = [instance["instance_id"] for instance in instances]
    if manifest_path.exists():
        existing = json.loads(manifest_path.read_text())
        existing_runtime = existing.get("runtime", {})
        existing_profile = existing.get("profile")
        if isinstance(existing_profile, dict) and "auth" not in existing_profile:
            existing_profile = {**existing_profile, "auth": "api_key"}
        comparisons = {
            "model profile": (existing_profile, profile.redacted()),
            "prompt": (existing.get("prompt_sha256"), prompt_sha256),
            "Codex version": (
                existing_runtime.get("codex_version"),
                runtime.codex_version,
            ),
            "ProgramBench version": (
                existing_runtime.get("programbench_version"),
                runtime.programbench_version,
            ),
            "task image tag": (
                existing_runtime.get("task_image_tag"),
                runtime.task_image_tag,
            ),
            "task image namespace": (
                existing_runtime.get("task_image_org", "programbench"),
                runtime.task_image_org,
            ),
            "Codex asset image": (
                existing_runtime.get("codex_asset_image"),
                runtime.codex_asset_image,
            ),
            "resources": (
                {
                    key: existing_runtime.get(key)
                    for key in ("docker_cpus", "docker_memory", "wall_time_seconds")
                },
                {
                    "docker_cpus": runtime.docker_cpus,
                    "docker_memory": runtime.docker_memory,
                    "wall_time_seconds": runtime.wall_time_seconds,
                },
            ),
        }
        if mismatches := [
            label for label, (old, new) in comparisons.items() if old != new
        ]:
            raise ValueError(
                f"Run directory {run_dir} was created with different {', '.join(mismatches)}. "
                "Use a new --run-name/--output directory."
            )
        instance_ids = sorted(set(existing.get("instances", [])) | set(instance_ids))
        created_at = existing.get("created_at", _utc_now())
    else:
        created_at = _utc_now()
    _write_json(
        manifest_path,
        {
            "created_at": created_at,
            "updated_at": _utc_now(),
            "profile": profile.redacted(),
            "instances": instance_ids,
            "runtime": runtime_metadata,
            "prompt_sha256": prompt_sha256,
        },
    )


def run_inference(
    instances: list[dict],
    run_dir: Path,
    profile: ModelProfile,
    runtime: RuntimeConfig,
    options: InferenceOptions,
) -> list[InstanceResult]:
    if options.workers < 1:
        raise ValueError("workers must be at least 1")
    if not instances:
        raise ValueError("No ProgramBench instances selected")
    if profile.auth_mode == "chatgpt":
        if options.workers != 1:
            raise ValueError(
                "ChatGPT login uses one writable auth.json and requires --workers 1"
            )
        if options.keep_containers:
            raise ValueError(
                "--keep-containers is disabled for ChatGPT login because the task "
                "container mounts the persistent login volume"
            )
        require_chatgpt_auth(runtime)
    auth_lock = (
        chatgpt_auth_lock(runtime)
        if profile.auth_mode == "chatgpt"
        else contextlib.nullcontext()
    )
    with auth_lock:
        runtime.output_root.mkdir(parents=True, exist_ok=True)
        _prepare_run_manifest(run_dir, instances, profile, runtime)
        shutil.copy2(runtime.prompt_path, run_dir / "prompt.md")
        _print(f"Run directory: {run_dir}")
        _print(
            f"Selected {len(instances)} instance(s), workers={options.workers}, profile={profile.name}"
        )
        if options.workers == 1:
            return [
                run_instance(instance, run_dir, profile, runtime, options)
                for instance in instances
            ]
        with concurrent.futures.ThreadPoolExecutor(
            max_workers=options.workers
        ) as executor:
            futures = [
                executor.submit(
                    run_instance, instance, run_dir, profile, runtime, options
                )
                for instance in instances
            ]
            return [
                future.result() for future in concurrent.futures.as_completed(futures)
            ]


def evaluate_run(
    run_dir: Path,
    *,
    workers: int,
    branch_workers: int,
    docker_cpus: int,
    force: bool = False,
) -> int:
    command = [
        "programbench",
        "eval",
        str(run_dir),
        "--workers",
        str(workers),
        "--branch-workers",
        str(branch_workers),
        "--docker-cpus",
        str(docker_cpus),
    ]
    if force:
        command.append("--force")
    environment = os.environ.copy()
    manifest_path = run_dir / "run.json"
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text())
        image_org = manifest.get("runtime", {}).get("task_image_org")
        if image_org:
            environment["PROGRAMBENCH_DOCKER_ORG"] = image_org
    result = subprocess.run(command, check=False, env=environment)
    if result.returncode == 0:
        subprocess.run(
            ["programbench", "info", str(run_dir)],
            check=False,
            env=environment,
        )
    return result.returncode
