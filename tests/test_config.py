from pathlib import Path

import pytest

from pb_runner.config import ConfigError, ModelProfile, RuntimeConfig, load_profile


def test_load_profile_expands_only_selected_profile_and_redacts_key(
    tmp_path: Path,
) -> None:
    config = tmp_path / "models.yaml"
    config.write_text(
        """
profiles:
  selected:
    model: ${MODEL_NAME}
    base_url: https://adapter.example/v1
    api_key_env: API_KEY
    headers_from_env:
      X-Tenant: TENANT
    reasoning_effort: high
  unused:
    model: ${UNSET_UNUSED_MODEL}
    base_url: https://unused.example/v1
    api_key_env: UNUSED_KEY
"""
    )

    profile = load_profile(
        config,
        "selected",
        {"MODEL_NAME": "model-1", "API_KEY": "top-secret", "TENANT": "bench"},
    )

    assert profile.model == "model-1"
    assert profile.api_key == "top-secret"
    assert profile.headers == {"X-Tenant": "bench"}
    assert "top-secret" not in repr(profile)
    assert "top-secret" not in str(profile.redacted())


def test_load_profile_reports_missing_environment_variable(tmp_path: Path) -> None:
    config = tmp_path / "models.yaml"
    config.write_text(
        """
profiles:
  model:
    model: ${MODEL_NAME}
    base_url: https://adapter.example/v1
    api_key_env: API_KEY
"""
    )

    with pytest.raises(ConfigError, match="MODEL_NAME"):
        load_profile(config, "model", {"API_KEY": "secret"})


def test_load_profile_accepts_max_reasoning_effort(tmp_path: Path) -> None:
    config = tmp_path / "models.yaml"
    config.write_text(
        """
profiles:
  model:
    model: model-1
    base_url: https://adapter.example/v1
    api_key_env: API_KEY
    reasoning_effort: max
"""
    )

    profile = load_profile(config, "model", {"API_KEY": "secret"})

    assert profile.reasoning_effort == "max"


def test_load_profile_accepts_separate_chat_base_url(tmp_path: Path) -> None:
    config = tmp_path / "models.yaml"
    config.write_text(
        """
profiles:
  model:
    model: model-1
    base_url: https://responses.example/v1
    chat_base_url: https://chat.example/v1/
    api_key_env: API_KEY
"""
    )

    profile = load_profile(config, "model", {"API_KEY": "secret"})

    assert profile.chat_base_url == "https://chat.example/v1"
    assert profile.redacted()["chat_base_url"] == "https://chat.example/v1"


def test_load_profile_rejects_chatty_invalid_url(tmp_path: Path) -> None:
    config = tmp_path / "models.yaml"
    config.write_text(
        """
profiles:
  model:
    model: model-1
    base_url: not-a-url
    api_key_env: API_KEY
"""
    )

    with pytest.raises(ConfigError, match="invalid base_url"):
        load_profile(config, "model", {"API_KEY": "secret"})


def test_profile_metadata_redacts_secret_shaped_config_keys() -> None:
    profile = ModelProfile(
        name="model",
        model="model-1",
        base_url="https://adapter.example/v1",
        api_key_env="API_KEY",
        api_key="secret",
        query_params={"api-version": "1"},
        codex_config={"nested": {"authorization": "also-secret", "safe": True}},
    )

    assert profile.redacted()["query_param_names"] == ["api-version"]
    assert profile.redacted()["codex_config"] == {
        "nested": {"authorization": "<redacted>", "safe": True}
    }


def test_runtime_config_accepts_programbench_image_namespace(tmp_path: Path) -> None:
    runtime = RuntimeConfig.from_env(
        {
            "PB_PROJECT_ROOT": str(tmp_path),
            "PROGRAMBENCH_DOCKER_ORG": "registry.example.com/programbench/",
        }
    )

    assert runtime.task_image_org == "registry.example.com/programbench"
