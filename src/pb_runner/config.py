from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml


class ConfigError(ValueError):
    pass


_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_REASONING_EFFORTS = {"minimal", "low", "medium", "high", "xhigh", "max"}
_REASONING_SUMMARIES = {"auto", "concise", "detailed", "none"}
_AUTH_MODES = {"api_key", "chatgpt"}
_CHATGPT_RESERVED_CODEX_KEYS = {
    "allow_login_shell",
    "approval_policy",
    "chatgpt_base_url",
    "cli_auth_credentials_store",
    "default_permissions",
    "experimental_realtime_ws_base_url",
    "forced_login_method",
    "hooks",
    "mcp_servers",
    "model_provider",
    "model_providers",
    "notify",
    "openai_base_url",
    "otel",
    "permissions",
    "projects",
    "sandbox_mode",
    "sandbox_workspace_write",
}
_SECRET_KEY_PATTERN = re.compile(
    r"key|token|secret|password|authorization", re.IGNORECASE
)


def _expand_env(value: Any, env: Mapping[str, str]) -> Any:
    if isinstance(value, str):
        missing = sorted(
            {name for name in _ENV_PATTERN.findall(value) if not env.get(name)}
        )
        if missing:
            raise ConfigError(f"Missing environment variable(s): {', '.join(missing)}")
        return _ENV_PATTERN.sub(lambda match: env[match.group(1)], value)
    if isinstance(value, list):
        return [_expand_env(item, env) for item in value]
    if isinstance(value, dict):
        return {key: _expand_env(item, env) for key, item in value.items()}
    return value


def _string_mapping(value: Any, field_name: str) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict) or not all(isinstance(k, str) for k in value):
        raise ConfigError(f"{field_name} must be a string mapping")
    return {key: str(item) for key, item in value.items()}


def _redact_mapping(value: dict[str, Any]) -> dict[str, Any]:
    redacted: dict[str, Any] = {}
    for key, item in value.items():
        if _SECRET_KEY_PATTERN.search(key):
            redacted[key] = "<redacted>"
        elif isinstance(item, dict):
            redacted[key] = _redact_mapping(item)
        elif isinstance(item, list):
            redacted[key] = [
                _redact_mapping(entry) if isinstance(entry, dict) else entry
                for entry in item
            ]
        else:
            redacted[key] = item
    return redacted


@dataclass(frozen=True)
class ModelProfile:
    name: str
    model: str
    base_url: str
    api_key_env: str
    api_key: str = field(repr=False)
    auth_mode: str = "api_key"
    chat_base_url: str | None = None
    reasoning_effort: str | None = None
    reasoning_summary: str | None = None
    context_window: int | None = None
    supports_reasoning_summaries: bool | None = None
    service_tier: str | None = None
    auth_header: str = "Authorization"
    auth_scheme: str = "Bearer"
    headers: dict[str, str] = field(default_factory=dict)
    query_params: dict[str, str] = field(default_factory=dict)
    codex_config: dict[str, Any] = field(default_factory=dict)

    def redacted(self) -> dict[str, Any]:
        return {
            "profile": self.name,
            "model": self.model,
            "auth": self.auth_mode,
            "base_url": self.base_url,
            **(
                {"chat_base_url": self.chat_base_url}
                if self.chat_base_url is not None
                else {}
            ),
            "api_key_env": self.api_key_env,
            "reasoning_effort": self.reasoning_effort,
            "reasoning_summary": self.reasoning_summary,
            "context_window": self.context_window,
            "supports_reasoning_summaries": self.supports_reasoning_summaries,
            "service_tier": self.service_tier,
            "auth_header": self.auth_header,
            "auth_scheme": self.auth_scheme,
            "header_names": sorted(self.headers),
            "query_param_names": sorted(self.query_params),
            "codex_config": _redact_mapping(self.codex_config),
        }


def load_profile(
    path: Path, name: str, env: Mapping[str, str] | None = None
) -> ModelProfile:
    environment = os.environ if env is None else env
    try:
        document = yaml.safe_load(path.read_text()) or {}
    except FileNotFoundError as exc:
        raise ConfigError(f"Model config not found: {path}") from exc
    except yaml.YAMLError as exc:
        raise ConfigError(f"Invalid YAML in {path}: {exc}") from exc

    profiles = document.get("profiles")
    if not isinstance(profiles, dict):
        raise ConfigError(f"{path} must contain a 'profiles' mapping")
    if name not in profiles:
        raise ConfigError(
            f"Unknown model profile '{name}'. Available: {', '.join(sorted(profiles))}"
        )
    if not isinstance(profiles[name], dict):
        raise ConfigError(f"Profile '{name}' must be a mapping")

    raw = _expand_env(profiles[name], environment)
    model = str(raw.get("model", "")).strip()
    auth_mode = str(raw.get("auth", "api_key")).strip().lower()
    base_url = str(raw.get("base_url", "")).rstrip("/")
    api_key_env = str(raw.get("api_key_env", "")).strip()
    chat_base_url: str | None = None
    if not model:
        raise ConfigError(f"Profile '{name}' has no model")
    if auth_mode not in _AUTH_MODES:
        raise ConfigError(f"Profile '{name}' auth must be one of {sorted(_AUTH_MODES)}")
    if auth_mode == "api_key":
        parsed_url = urlparse(base_url)
        if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
            raise ConfigError(f"Profile '{name}' has an invalid base_url: {base_url!r}")
        if (
            parsed_url.query
            or parsed_url.fragment
            or parsed_url.username
            or parsed_url.password
        ):
            raise ConfigError(
                f"Profile '{name}' base_url must not contain credentials, a query, or a fragment"
            )
        if not api_key_env:
            raise ConfigError(f"Profile '{name}' has no api_key_env")
        api_key = environment.get(api_key_env, "")
        if not api_key:
            raise ConfigError(f"Environment variable {api_key_env} is empty or unset")

        raw_chat_base_url = raw.get("chat_base_url")
        if raw_chat_base_url is not None:
            chat_base_url = str(raw_chat_base_url).rstrip("/")
            parsed_chat_url = urlparse(chat_base_url)
            if (
                parsed_chat_url.scheme not in {"http", "https"}
                or not parsed_chat_url.netloc
            ):
                raise ConfigError(
                    f"Profile '{name}' has an invalid chat_base_url: {chat_base_url!r}"
                )
            if (
                parsed_chat_url.query
                or parsed_chat_url.fragment
                or parsed_chat_url.username
                or parsed_chat_url.password
            ):
                raise ConfigError(
                    f"Profile '{name}' chat_base_url must not contain credentials, "
                    "a query, or a fragment"
                )
    else:
        unsupported = sorted(
            field_name
            for field_name in (
                "base_url",
                "chat_base_url",
                "api_key_env",
                "auth_header",
                "auth_scheme",
                "headers",
                "headers_from_env",
                "query_params",
            )
            if field_name in raw
        )
        if unsupported:
            raise ConfigError(
                f"Profile '{name}' uses ChatGPT login and must not set "
                f"{', '.join(unsupported)}"
            )
        base_url = ""
        api_key_env = ""
        api_key = ""

    reasoning_effort = raw.get("reasoning_effort")
    if reasoning_effort is not None and reasoning_effort not in _REASONING_EFFORTS:
        raise ConfigError(
            f"Profile '{name}' reasoning_effort must be one of {sorted(_REASONING_EFFORTS)}"
        )
    reasoning_summary = raw.get("reasoning_summary")
    if reasoning_summary is not None and reasoning_summary not in _REASONING_SUMMARIES:
        raise ConfigError(
            f"Profile '{name}' reasoning_summary must be one of {sorted(_REASONING_SUMMARIES)}"
        )

    headers = _string_mapping(raw.get("headers"), f"profiles.{name}.headers")
    for header, env_name in _string_mapping(
        raw.get("headers_from_env"), f"profiles.{name}.headers_from_env"
    ).items():
        if not environment.get(env_name):
            raise ConfigError(
                f"Environment variable {env_name} for header {header} is empty or unset"
            )
        headers[header] = environment[env_name]

    context_window = raw.get("context_window")
    if context_window is not None and (
        not isinstance(context_window, int) or context_window <= 0
    ):
        raise ConfigError(f"Profile '{name}' context_window must be a positive integer")
    supports_summaries = raw.get("supports_reasoning_summaries")
    if supports_summaries is not None and not isinstance(supports_summaries, bool):
        raise ConfigError(
            f"Profile '{name}' supports_reasoning_summaries must be boolean"
        )
    codex_config = raw.get("codex_config") or {}
    if not isinstance(codex_config, dict):
        raise ConfigError(f"Profile '{name}' codex_config must be a mapping")
    if auth_mode == "chatgpt":
        reserved = sorted(
            str(key)
            for key in codex_config
            if str(key).split(".", 1)[0] in _CHATGPT_RESERVED_CODEX_KEYS
        )
        if reserved:
            raise ConfigError(
                f"Profile '{name}' codex_config cannot override security-sensitive "
                f"settings when using ChatGPT login: {', '.join(reserved)}"
            )

    return ModelProfile(
        name=name,
        model=model,
        base_url=base_url,
        api_key_env=api_key_env,
        api_key=api_key,
        auth_mode=auth_mode,
        chat_base_url=chat_base_url,
        reasoning_effort=reasoning_effort,
        reasoning_summary=reasoning_summary,
        context_window=context_window,
        supports_reasoning_summaries=supports_summaries,
        service_tier=raw.get("service_tier"),
        auth_header=str(raw.get("auth_header", "Authorization")),
        auth_scheme=str(raw.get("auth_scheme", "Bearer")),
        headers=headers,
        query_params=_string_mapping(
            raw.get("query_params"), f"profiles.{name}.query_params"
        ),
        codex_config=codex_config,
    )


@dataclass(frozen=True)
class RuntimeConfig:
    project_root: Path
    output_root: Path
    prompt_path: Path
    task_dockerfile: Path
    codex_asset_image: str
    proxy_image: str
    task_image_org: str
    task_image_tag: str
    docker_cpus: float
    docker_memory: str
    wall_time_seconds: int
    codex_version: str
    programbench_version: str
    openai_auth_path: Path = Path("/openai-auth/auth.json")
    openai_auth_volume: str = "programbench-codex-openai-auth"
    dsh_asset_image: str = "programbench-dsh-assets:0.1.0-rc.6"
    dsh_version: str = "0.1.0-rc.6"
    kimi_asset_image: str = "programbench-kimi-assets:0.36.0"
    kimi_version: str = "0.36.0"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> RuntimeConfig:
        environment = os.environ if env is None else env
        project_root = Path(environment.get("PB_PROJECT_ROOT", Path.cwd())).resolve()
        return cls(
            project_root=project_root,
            output_root=Path(
                environment.get("PB_OUTPUT_ROOT", project_root / "runs")
            ).resolve(),
            prompt_path=Path(
                environment.get(
                    "PB_PROMPT_PATH", project_root / "prompts" / "programbench.md"
                )
            ).resolve(),
            task_dockerfile=Path(
                environment.get(
                    "PB_TASK_DOCKERFILE", project_root / "docker" / "task.Dockerfile"
                )
            ).resolve(),
            openai_auth_path=Path(
                environment.get("PB_OPENAI_AUTH_PATH", "/openai-auth/auth.json")
            ),
            openai_auth_volume=(
                environment.get(
                    "PB_OPENAI_AUTH_VOLUME", "programbench-codex-openai-auth"
                ).strip()
                or "programbench-codex-openai-auth"
            ),
            codex_asset_image=environment.get(
                "PB_CODEX_ASSET_IMAGE", "programbench-codex-assets:0.147.0"
            ),
            proxy_image=environment.get(
                "PB_PROXY_IMAGE", "programbench-codex-proxy:local"
            ),
            task_image_org=(
                environment.get("PROGRAMBENCH_DOCKER_ORG", "programbench")
                .strip()
                .rstrip("/")
                or "programbench"
            ),
            task_image_tag=environment.get("PB_TASK_IMAGE_TAG", "task_cleanroom_v6"),
            docker_cpus=float(environment.get("PB_DOCKER_CPUS", "20")),
            docker_memory=environment.get("PB_DOCKER_MEMORY", "60g"),
            wall_time_seconds=int(environment.get("PB_WALL_TIME_SECONDS", "21600")),
            codex_version=environment.get("CODEX_VERSION", "0.147.0"),
            programbench_version=environment.get("PROGRAMBENCH_VERSION", "1.2.4"),
            dsh_asset_image=environment.get(
                "PB_DSH_ASSET_IMAGE", "programbench-dsh-assets:0.1.0-rc.6"
            ),
            dsh_version=environment.get("DSH_VERSION", "0.1.0-rc.6"),
            kimi_asset_image=environment.get(
                "PB_KIMI_ASSET_IMAGE", "programbench-kimi-assets:0.36.0"
            ),
            kimi_version=environment.get("KIMI_CODE_VERSION", "0.36.0"),
        )
