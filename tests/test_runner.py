from dataclasses import replace
from pathlib import Path

import pytest

from pb_runner.config import ModelProfile, RuntimeConfig
from pb_runner.runner import (
    _prepare_run_manifest,
    _proxy_env_file,
    _summarize_dsh,
    _start_task,
    codex_exec_args,
    dsh_exec_args,
    evaluate_run,
    instance_image,
    select_instances,
)


def _profile() -> ModelProfile:
    return ModelProfile(
        name="test",
        model="model-1",
        base_url="https://api.example/v1",
        api_key_env="REAL_API_KEY",
        api_key="upstream-secret",
        reasoning_effort="high",
        reasoning_summary="none",
    )


def test_instance_image_uses_programbench_separator() -> None:
    assert instance_image("sharkdp__hyperfine.327d5f4", "task_cleanroom_v6") == (
        "programbench/sharkdp_1776_hyperfine.327d5f4:task_cleanroom_v6"
    )


def test_instance_image_accepts_registry_namespace() -> None:
    assert instance_image(
        "sharkdp__hyperfine.327d5f4",
        "task_cleanroom_v6",
        "registry.example.com/programbench/",
    ) == (
        "registry.example.com/programbench/"
        "sharkdp_1776_hyperfine.327d5f4:task_cleanroom_v6"
    )


def test_codex_command_is_noninteractive_and_does_not_receive_upstream_key() -> None:
    args = codex_exec_args("task", _profile(), "proxy-token")
    rendered = " ".join(args)

    assert "/opt/codex/vendor/bin/codex exec" in rendered
    assert "--json" in args
    assert "--dangerously-bypass-approvals-and-sandbox" in args
    assert 'web_search="disabled"' in args
    assert "agents.enabled=false" in args
    assert "upstream-secret" not in rendered
    assert "proxy-token" in rendered


def test_dsh_command_is_headless_and_does_not_receive_upstream_key() -> None:
    args = dsh_exec_args("task", _profile(), "proxy-token", "solve the task")
    rendered = " ".join(args)

    assert "/opt/dsh/node_modules/@deepseek-ai/dsh/lib/bin.js" in args
    assert "--profile headless" in rendered
    assert "--patch /opt/dsh/programbench.cordis.patch.yml" in rendered
    assert "DSH_PERMISSION_MODE=danger-full-access" in args
    assert "DSH_TELEMETRY_DISABLED=1" in args
    assert "upstream-secret" not in rendered
    assert "DEEPSEEK_API_KEY=proxy-token" in args
    assert args[-1] == "solve the task"


def test_chat_proxy_uses_profile_chat_base_url() -> None:
    profile = replace(_profile(), chat_base_url="https://chat.example/v1")
    env_file = _proxy_env_file(profile, "proxy-token", "chat_completions")
    try:
        values = dict(
            line.split("=", 1) for line in env_file.read_text().splitlines()
        )
    finally:
        env_file.unlink()

    assert values["PB_PROXY_API_MODE"] == "chat_completions"
    assert values["UPSTREAM_BASE_URL"] == "https://chat.example/v1"
    assert values["UPSTREAM_API_KEY"] == "upstream-secret"


def test_dsh_summary_aggregates_session_usage(tmp_path: Path) -> None:
    instance_dir = tmp_path / "instance"
    session_dir = instance_dir / "dsh-sessions" / "project" / "session"
    session_dir.mkdir(parents=True)
    (instance_dir / "instance.dsh.stdout.log").write_text("done\n")
    (instance_dir / "instance.dsh.stderr.log").write_text("")
    (session_dir / "session.jsonl").write_text(
        '\n'.join(
            [
                '{"type":"session","version":0}',
                '{"type":"assistant/message","data":{"usage":'
                '{"inputTokens":10,"cacheReadTokens":4,"outputTokens":6,'
                '"reasoningTokens":3}}}',
            ]
        )
        + "\n"
    )

    summary = _summarize_dsh(instance_dir)

    assert summary["final_message"] == "done"
    assert summary["usage"] == {
        "input_tokens": 10,
        "cached_input_tokens": 4,
        "output_tokens": 6,
        "reasoning_output_tokens": 3,
    }


def test_start_task_creates_codex_home_before_codex_runs() -> None:
    class RecordingDocker:
        def __init__(self) -> None:
            self.calls: list[list[str]] = []

        def run(self, args: list[str], **kwargs: object) -> None:
            self.calls.append(args)

    docker = RecordingDocker()
    runtime = type(
        "Runtime",
        (),
        {"docker_cpus": 1, "docker_memory": "1g"},
    )()

    _start_task(docker, runtime, "task:latest", "task-name", "network-name")

    assert [
        "exec",
        "--user",
        "agent",
        "task-name",
        "mkdir",
        "-p",
        "/tmp/pb-codex-home",
    ] in docker.calls


def test_start_task_creates_dsh_home_for_dsh_runs() -> None:
    class RecordingDocker:
        def __init__(self) -> None:
            self.calls: list[list[str]] = []

        def run(self, args: list[str], **kwargs: object) -> None:
            self.calls.append(args)

    docker = RecordingDocker()
    runtime = type(
        "Runtime",
        (),
        {"docker_cpus": 1, "docker_memory": "1g"},
    )()

    _start_task(
        docker,
        runtime,
        "task:latest",
        "task-name",
        "network-name",
        "dsh",
    )

    assert [
        "exec",
        "--user",
        "agent",
        "task-name",
        "mkdir",
        "-p",
        "/tmp/pb-dsh-home",
    ] in docker.calls


def test_select_instances_excludes_packaged_test_fixture(monkeypatch) -> None:
    monkeypatch.setattr(
        "pb_runner.runner.load_all_instances",
        lambda include_tests: [
            {"instance_id": "testorg__calculator.abc1234"},
            {"instance_id": "sharkdp__hyperfine.327d5f4"},
        ],
    )

    assert [item["instance_id"] for item in select_instances()] == [
        "sharkdp__hyperfine.327d5f4"
    ]


def test_run_manifest_rejects_mixed_model_runs(tmp_path: Path) -> None:
    prompt = tmp_path / "prompt.md"
    prompt.write_text("task")
    runtime = RuntimeConfig(
        project_root=tmp_path,
        output_root=tmp_path,
        prompt_path=prompt,
        task_dockerfile=tmp_path / "task.Dockerfile",
        codex_asset_image="codex:1",
        proxy_image="proxy:1",
        task_image_org="programbench",
        task_image_tag="task_cleanroom_v6",
        docker_cpus=1,
        docker_memory="1g",
        wall_time_seconds=60,
        codex_version="1",
        programbench_version="1",
    )
    instances = [{"instance_id": "owner__repo.abc1234"}]
    _prepare_run_manifest(tmp_path, instances, _profile(), runtime)

    with pytest.raises(ValueError, match="different model profile"):
        _prepare_run_manifest(
            tmp_path,
            instances,
            replace(_profile(), model="model-2"),
            runtime,
        )


def test_run_manifest_rejects_mixed_harnesses(tmp_path: Path) -> None:
    prompt = tmp_path / "prompt.md"
    prompt.write_text("task")
    runtime = RuntimeConfig(
        project_root=tmp_path,
        output_root=tmp_path,
        prompt_path=prompt,
        task_dockerfile=tmp_path / "task.Dockerfile",
        codex_asset_image="codex:1",
        proxy_image="proxy:1",
        task_image_org="programbench",
        task_image_tag="task_cleanroom_v6",
        docker_cpus=1,
        docker_memory="1g",
        wall_time_seconds=60,
        codex_version="1",
        programbench_version="1",
        dsh_asset_image="dsh:1",
        dsh_version="1",
    )
    instances = [{"instance_id": "owner__repo.abc1234"}]
    _prepare_run_manifest(tmp_path, instances, _profile(), runtime, "codex")

    with pytest.raises(ValueError, match="different harness"):
        _prepare_run_manifest(tmp_path, instances, _profile(), runtime, "dsh")


def test_run_manifest_rejects_different_task_image_namespace(tmp_path: Path) -> None:
    prompt = tmp_path / "prompt.md"
    prompt.write_text("task")
    runtime = RuntimeConfig(
        project_root=tmp_path,
        output_root=tmp_path,
        prompt_path=prompt,
        task_dockerfile=tmp_path / "task.Dockerfile",
        codex_asset_image="codex:1",
        proxy_image="proxy:1",
        task_image_org="programbench",
        task_image_tag="task_cleanroom_v6",
        docker_cpus=1,
        docker_memory="1g",
        wall_time_seconds=60,
        codex_version="1",
        programbench_version="1",
    )
    instances = [{"instance_id": "owner__repo.abc1234"}]
    _prepare_run_manifest(tmp_path, instances, _profile(), runtime)

    with pytest.raises(ValueError, match="different task image namespace"):
        _prepare_run_manifest(
            tmp_path,
            instances,
            _profile(),
            replace(runtime, task_image_org="registry.example.com/programbench"),
        )


def test_evaluate_run_uses_manifest_task_image_namespace(
    tmp_path: Path, monkeypatch
) -> None:
    (tmp_path / "run.json").write_text(
        '{"runtime":{"task_image_org":"registry.example.com/programbench"}}'
    )
    calls = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        return type("Result", (), {"returncode": 0})()

    monkeypatch.setattr("pb_runner.runner.subprocess.run", fake_run)

    assert evaluate_run(
        tmp_path,
        workers=1,
        branch_workers=1,
        docker_cpus=1,
        docker_memory="4g",
    ) == 0
    assert len(calls) == 2
    assert all(
        kwargs["env"]["PROGRAMBENCH_DOCKER_ORG"]
        == "registry.example.com/programbench"
        for _, kwargs in calls
    )
    assert all(
        kwargs["env"]["PROGRAMBENCH_DOCKER_EXECUTABLE"] == "pb-eval-docker"
        for _, kwargs in calls
    )
    assert all(
        kwargs["env"]["PB_EVAL_DOCKER_MEMORY"] == "4g"
        for _, kwargs in calls
    )
    assert all(
        kwargs["env"]["PB_EVAL_DOCKER_REAL_EXECUTABLE"] == "docker"
        for _, kwargs in calls
    )
    assert all(kwargs["env"]["PB_EVAL_LIVE"] == "1" for _, kwargs in calls)
