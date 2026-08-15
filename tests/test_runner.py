import io
import json
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from pb_runner.config import ModelProfile, RuntimeConfig
from pb_runner.runner import (
    InferenceOptions,
    _build_task_image,
    _capture_dsh_session_stream,
    _collect_codex_session,
    _collect_kimi_sessions,
    _copy_required,
    _dsh_progress_message,
    _kimi_config,
    _prepare_kimi_config,
    _prepare_run_manifest,
    _proxy_env_file,
    _start_task,
    _summarize_codex,
    _summarize_dsh,
    _summarize_kimi,
    _sync_dsh_trace,
    chatgpt_auth_lock,
    codex_exec_args,
    dsh_exec_args,
    dsh_session_stream_args,
    evaluate_run,
    instance_image,
    kimi_exec_args,
    require_chatgpt_auth,
    run_inference,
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


def _chatgpt_profile() -> ModelProfile:
    return ModelProfile(
        name="openai-login",
        model="gpt-5.6-sol",
        base_url="",
        api_key_env="",
        api_key="",
        auth_mode="chatgpt",
        reasoning_effort="max",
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


def test_task_image_cache_key_includes_build_inputs(tmp_path: Path) -> None:
    class RecordingDocker:
        def run(self, args: list[str], **kwargs: object) -> None:
            pass

        def image_exists(self, image: str) -> bool:
            return image == "codex-assets:test"

        def image_id(self, image: str) -> str:
            return {
                "programbench/owner_1776_repo.abc1234:task_cleanroom_v6": "source-id",
                "codex-assets:test": "asset-id",
            }[image]

    dockerfile = tmp_path / "task.Dockerfile"
    wrapper = tmp_path / "bwrap-agent-wrapper.sh"
    dockerfile.write_text("FROM scratch\n")
    wrapper.write_text("#!/bin/sh\n")
    runtime = type(
        "Runtime",
        (),
        {
            "task_image_tag": "task_cleanroom_v6",
            "task_image_org": "programbench",
            "codex_asset_image": "codex-assets:test",
            "dsh_asset_image": "dsh-assets:test",
            "kimi_asset_image": "kimi-assets:test",
            "task_dockerfile": dockerfile,
        },
    )()

    _, first = _build_task_image(
        RecordingDocker(), runtime, "owner__repo.abc1234", "codex"
    )
    wrapper.write_text("#!/bin/sh\n# changed\n")
    _, second = _build_task_image(
        RecordingDocker(), runtime, "owner__repo.abc1234", "codex"
    )

    assert first != second


def test_codex_command_is_noninteractive_and_does_not_receive_upstream_key() -> None:
    args = codex_exec_args("task", _profile(), "proxy-token")
    rendered = " ".join(args)

    assert "/opt/codex/vendor/bin/codex exec" in rendered
    assert "--json" in args
    assert "--ephemeral" not in args
    assert "--dangerously-bypass-approvals-and-sandbox" in args
    assert 'history.persistence="none"' in args
    assert 'web_search="disabled"' in args
    assert "agents.enabled=false" in args
    assert "upstream-secret" not in rendered
    assert "proxy-token" in rendered
    assert args[args.index("--user") + 1] == "agent"


def test_chatgpt_codex_command_uses_native_auth_and_protects_login_dir() -> None:
    args = codex_exec_args("task", _chatgpt_profile(), "must-not-be-forwarded")
    rendered = " ".join(args)

    assert "--strict-config" in args
    assert "SSL_CERT_FILE=/opt/codex/ca-certificates.crt" in args
    assert "--dangerously-bypass-approvals-and-sandbox" not in args
    assert "must-not-be-forwarded" not in rendered
    assert "programbench_proxy" not in rendered
    assert "allow_managed_hooks_only" not in rendered
    assert 'forced_login_method="chatgpt"' in args
    assert 'default_permissions="pb_benchmark"' in args
    assert any(
        item.startswith("projects=") and '"trust_level" = "untrusted"' in item
        for item in args
    )
    permissions = next(
        item for item in args if item.startswith("permissions.pb_benchmark=")
    )
    assert '"/tmp/pb-codex-home" = "deny"' in permissions
    assert '"enabled" = false' in permissions
    assert args[args.index("--user") + 1] == "root"


def test_codex_bwrap_wrapper_does_not_use_unsupported_setuid_mode() -> None:
    project_root = Path(__file__).resolve().parents[1]
    dockerfile = (project_root / "docker" / "task.Dockerfile").read_text()
    wrapper = (project_root / "docker" / "bwrap-agent-wrapper.sh").read_text()

    assert "chmod 4755" not in dockerfile
    assert "bwrap-agent-wrapper.sh" in dockerfile
    assert "id -u agent" in wrapper
    assert "--uid" in wrapper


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


def test_dsh_session_stream_uses_bundled_node_and_internal_session_root() -> None:
    args = dsh_session_stream_args("task")

    assert args[:4] == ["exec", "--user", "agent", "task"]
    assert "/opt/dsh/bin/node" in args
    assert "/tmp/pb-dsh-home/sessions" in args
    assert "/tmp/pb-dsh-home/.pb-session-stream-stop" in args
    script = args[args.index("-e") + 1]
    assert 'entry.name === "session.jsonl"' in script
    assert "delegationDepth" in script


def test_dsh_session_stream_preserves_jsonl_and_prints_concise_progress(
    monkeypatch,
) -> None:
    lines = [
        '{"type":"turn/start","data":{"turn":1}}\n',
        '{"type":"step/start","data":{"turn":1,"step":1}}\n',
        (
            '{"type":"tool/call","data":{"turn":1,"step":1,'
            '"callId":"call-1","name":"bash","arguments":{"command":"secret"}}}\n'
        ),
        (
            '{"type":"tool/result","data":{"turn":1,"step":1,'
            '"message":{"source":{"callId":"call-1"},"content":[]}}}\n'
        ),
        (
            '{"type":"assistant/message","data":{"turn":1,"step":1,'
            '"message":{"content":"must not be printed"},"usage":'
            '{"inputTokens":10,"cacheReadTokens":4,"outputTokens":6,'
            '"reasoningTokens":3}}}\n'
        ),
        (
            '{"type":"turn/end","data":{"turn":1,'
            '"reason":{"kind":"completed"}}}\n'
        ),
    ]
    source = io.StringIO("".join(lines))
    destination = io.StringIO()
    progress: list[str] = []
    monkeypatch.setattr("pb_runner.runner._print", progress.append)

    _capture_dsh_session_stream(source, destination, "owner__repo.abc1234")

    assert destination.getvalue() == "".join(lines)
    assert progress == [
        "[owner__repo.abc1234] dsh: turn 1 started",
        "[owner__repo.abc1234] dsh: step 1.1 started",
        "[owner__repo.abc1234] dsh: tool bash started",
        "[owner__repo.abc1234] dsh: tool bash finished",
        (
            "[owner__repo.abc1234] dsh: step 1.1 model response "
            "(input=10, cached=4, output=6, reasoning=3)"
        ),
        "[owner__repo.abc1234] dsh: turn 1 completed",
    ]
    assert all("secret" not in message for message in progress)
    assert all("must not be printed" not in message for message in progress)


def test_dsh_progress_marks_failed_tool_results() -> None:
    tools = {"call-1": "bash"}
    event = {
        "type": "tool/result",
        "data": {
            "message": {
                "source": {"callId": "call-1"},
                "content": [{"type": "tool-result", "isError": True}],
            }
        },
    }

    assert _dsh_progress_message(event, tools) == "tool bash failed"


def test_dsh_progress_tolerates_invalid_usage_counts() -> None:
    event = {
        "type": "assistant/message",
        "data": {
            "turn": 2,
            "step": 3,
            "usage": {
                "inputTokens": "unknown",
                "cacheReadTokens": None,
                "outputTokens": [],
                "reasoningTokens": False,
            },
        },
    }

    assert _dsh_progress_message(event, {}) == (
        "step 2.3 model response (input=0, cached=0, output=0, reasoning=0)"
    )


def test_kimi_command_is_headless_and_does_not_receive_any_key() -> None:
    args = kimi_exec_args("task", _profile(), "solve the task")
    rendered = " ".join(args)

    assert "/opt/kimi/node_modules/@moonshot-ai/kimi-code/dist/main.mjs" in args
    assert "--prompt" in args
    assert "--output-format" in args
    assert "stream-json" in args
    assert "--agent-file" in args
    assert "--skills-dir" in args
    assert "--auto" not in args
    assert "--yolo" not in args
    assert "KIMI_DISABLE_TELEMETRY=1" in args
    assert "KIMI_CODE_NO_AUTO_UPDATE=1" in args
    assert "upstream-secret" not in rendered
    assert "proxy-token" not in rendered
    assert args[args.index("--prompt") + 1] == "solve the task"


def test_kimi_config_routes_only_the_ephemeral_key_through_proxy() -> None:
    config = _kimi_config(replace(_profile(), reasoning_effort="max"), "proxy-token")

    assert 'base_url = "http://model-proxy:8080/v1"' in config
    assert 'api_key = "proxy-token"' in config
    assert 'model = "model-1"' in config
    assert 'effort = "max"' in config
    assert "max_context_size = 262144" in config
    assert "upstream-secret" not in config


def test_kimi_config_is_written_over_stdin_without_keys_in_docker_args() -> None:
    class RecordingDocker:
        def __init__(self) -> None:
            self.calls: list[tuple[list[str], dict[str, object]]] = []

        def run(self, args: list[str], **kwargs: object) -> None:
            self.calls.append((args, kwargs))

    docker = RecordingDocker()

    _prepare_kimi_config(docker, "task", _profile(), "proxy-token")

    assert len(docker.calls) == 2
    rendered_args = " ".join(item for args, _ in docker.calls for item in args)
    assert "proxy-token" not in rendered_args
    assert "upstream-secret" not in rendered_args
    config_input = str(docker.calls[0][1]["input_text"])
    assert 'api_key = "proxy-token"' in config_input
    assert "upstream-secret" not in config_input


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
        '{"type":"session","version":0}\n'
        '{"type":"assistant/message","data":{"usage":'
        '{"inputTokens":10,"cacheReadTokens":4,"outputTokens":6,'
        '"reasoningTokens":3}}}\n'
    )

    summary = _summarize_dsh(instance_dir)

    assert summary["final_message"] == "done"
    assert summary["usage"] == {
        "input_tokens": 10,
        "cached_input_tokens": 4,
        "output_tokens": 6,
        "reasoning_output_tokens": 3,
    }


def test_sync_dsh_trace_prefers_main_session(tmp_path: Path) -> None:
    instance_dir = tmp_path / "instance"
    main = instance_dir / "dsh-sessions" / "project" / "session-main"
    child = instance_dir / "dsh-sessions" / "project" / "session-child"
    main.mkdir(parents=True)
    child.mkdir(parents=True)
    main_content = (
        '{"type":"session","delegationDepth":0}\n'
        '{"type":"turn/end","data":{"turn":1}}\n'
    )
    (main / "session.jsonl").write_text(main_content)
    (child / "session.jsonl").write_text(
        '{"type":"session","delegationDepth":1}\n'
    )

    selected = _sync_dsh_trace(instance_dir)

    assert selected == main / "session.jsonl"
    assert (instance_dir / "instance.dsh.jsonl").read_text() == main_content


def test_sync_dsh_trace_rejects_compressed_only_sessions(tmp_path: Path) -> None:
    instance_dir = tmp_path / "instance"
    session = instance_dir / "dsh-sessions" / "project" / "session"
    session.mkdir(parents=True)
    (session / "session.jsonl.zstd").write_bytes(b"compressed")

    with pytest.raises(RuntimeError, match="only compressed session logs"):
        _sync_dsh_trace(instance_dir)


def test_required_artifact_copy_reports_docker_failure(tmp_path: Path) -> None:
    class FailingDocker:
        def run(self, args: list[str], **kwargs: object):
            return subprocess.CompletedProcess(args, 1, "missing source")

    with pytest.raises(RuntimeError, match="missing source"):
        _copy_required(
            FailingDocker(),
            "task:/tmp/session",
            tmp_path / "session",
            "DSH sessions",
        )


def test_collect_codex_session_copies_only_current_native_rollout(
    tmp_path: Path,
) -> None:
    session_id = "019ffa80-f0b3-7ec1-b314-64fadde424d9"
    instance_dir = tmp_path / "owner__repo.abc1234"
    instance_dir.mkdir()
    (instance_dir / f"{instance_dir.name}.codex.jsonl").write_text(
        '{"type":"thread.started","thread_id":"'
        f"{session_id}"
        '"}\n'
    )
    remote = (
        "/tmp/pb-codex-home/sessions/2026/08/15/"
        f"rollout-2026-08-15T08-23-56-{session_id}.jsonl"
    )

    class RecordingDocker:
        def __init__(self) -> None:
            self.calls: list[list[str]] = []

        def run(self, args: list[str], **kwargs: object):
            self.calls.append(args)
            if args[0] == "exec":
                return subprocess.CompletedProcess(args, 0, remote + "\n")
            destination = Path(args[2])
            destination.write_text(
                '{"type":"session_meta","payload":{"id":"'
                f"{session_id}"
                '","session_id":""}}\n'
            )
            return subprocess.CompletedProcess(args, 0, "")

    docker = RecordingDocker()
    copied = _collect_codex_session(docker, "task", instance_dir)

    assert copied == (
        instance_dir
        / "codex-sessions"
        / "2026"
        / "08"
        / "15"
        / f"rollout-2026-08-15T08-23-56-{session_id}.jsonl"
    )
    assert docker.calls[1][1] == f"task:{remote}"
    assert docker.calls[1][1] != "task:/tmp/pb-codex-home/sessions"
    manifest = json.loads((instance_dir / "codex-session.json").read_text())
    assert manifest == {
        "session_id": session_id,
        "rollout": (
            "codex-sessions/2026/08/15/"
            f"rollout-2026-08-15T08-23-56-{session_id}.jsonl"
        ),
    }
    summary = _summarize_codex(instance_dir)
    assert summary["session_id"] == session_id
    assert summary["session_files"] == [manifest["rollout"]]


def test_collect_codex_session_requires_thread_started(tmp_path: Path) -> None:
    instance_dir = tmp_path / "instance"
    instance_dir.mkdir()
    (instance_dir / "instance.codex.jsonl").write_text(
        '{"type":"turn.completed"}\n'
    )

    with pytest.raises(RuntimeError, match="did not contain thread.started"):
        _collect_codex_session(object(), "task", instance_dir)


def test_collect_kimi_sessions_requires_replayable_native_artifacts(
    tmp_path: Path,
) -> None:
    instance_dir = tmp_path / "instance"
    instance_dir.mkdir()

    class RecordingDocker:
        def run(self, args: list[str], **kwargs: object):
            destination = Path(args[2])
            if args[1].endswith("/sessions"):
                session = destination / "workspace" / "session"
                agent = session / "agents" / "main"
                agent.mkdir(parents=True)
                (session / "state.json").write_text("{}\n")
                (agent / "wire.jsonl").write_text('{"type":"turn"}\n')
            else:
                destination.write_text('{"id":"session"}\n')
            return subprocess.CompletedProcess(args, 0, "")

    _collect_kimi_sessions(RecordingDocker(), "task", instance_dir)

    assert (instance_dir / "kimi-session-index.jsonl").is_file()
    assert list((instance_dir / "kimi-sessions").rglob("state.json"))
    assert list((instance_dir / "kimi-sessions").rglob("wire.jsonl"))


def test_collect_kimi_sessions_rejects_missing_wire_trace(tmp_path: Path) -> None:
    instance_dir = tmp_path / "instance"
    instance_dir.mkdir()

    class IncompleteDocker:
        def run(self, args: list[str], **kwargs: object):
            destination = Path(args[2])
            if args[1].endswith("/sessions"):
                destination.mkdir()
                (destination / "state.json").write_text("{}\n")
            else:
                destination.write_text('{"id":"session"}\n')
            return subprocess.CompletedProcess(args, 0, "")

    with pytest.raises(RuntimeError, match="replayable wire.jsonl"):
        _collect_kimi_sessions(IncompleteDocker(), "task", instance_dir)


def test_kimi_summary_uses_last_message_and_aggregates_all_agents(
    tmp_path: Path,
) -> None:
    instance_dir = tmp_path / "instance"
    main_dir = instance_dir / "kimi-sessions" / "workspace" / "session" / "agents" / "main"
    child_dir = (
        instance_dir
        / "kimi-sessions"
        / "workspace"
        / "session"
        / "agents"
        / "agent-1"
    )
    main_dir.mkdir(parents=True)
    child_dir.mkdir(parents=True)
    (instance_dir / "instance.kimi.jsonl").write_text(
        '{"role":"meta","type":"system.version","version":"0.36.0"}\n'
        '{"role":"assistant","tool_calls":[{"type":"function"}]}\n'
        '{"role":"tool","tool_call_id":"1","content":"ok"}\n'
        '{"role":"assistant","content":"done"}\n'
    )
    (instance_dir / "instance.kimi.stderr.log").write_text("thinking log\n")
    (main_dir / "wire.jsonl").write_text(
        '{"type":"usage.record","model":"k3","usage":'
        '{"inputOther":10,"output":6,"inputCacheRead":4,'
        '"inputCacheCreation":2}}\n'
    )
    (child_dir / "wire.jsonl").write_text(
        '{"type":"usage.record","model":"k3","usage":'
        '{"inputOther":3,"output":2,"inputCacheRead":1,'
        '"inputCacheCreation":0}}\n'
    )

    summary = _summarize_kimi(instance_dir)

    assert summary["final_message"] == "done"
    assert summary["stderr"] == "thinking log"
    assert summary["usage"] == {
        "input_tokens": 20,
        "cached_input_tokens": 5,
        "output_tokens": 8,
        "reasoning_output_tokens": 0,
    }
    assert len(summary["session_files"]) == 2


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

    run_call = docker.calls[0]
    assert ["--security-opt", "no-new-privileges"] == run_call[
        run_call.index("--security-opt") : run_call.index("--security-opt") + 2
    ]
    assert [
        "exec",
        "--user",
        "agent",
        "task-name",
        "mkdir",
        "-p",
        "/tmp/pb-codex-home",
    ] in docker.calls


def test_start_task_mounts_chatgpt_auth_and_connects_model_network() -> None:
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
        chatgpt_auth_volume="pb-auth",
    )

    assert any(
        "type=volume,source=pb-auth,target=/tmp/pb-codex-home" in call
        for call in docker.calls
    )
    run_call = docker.calls[0]
    assert run_call[run_call.index("--user") + 1] == "root"
    for capability in ("SYS_ADMIN", "SYS_CHROOT", "SETUID", "SETGID"):
        assert capability in run_call
    assert "seccomp=unconfined" in run_call
    assert "apparmor=unconfined" in run_call
    assert "no-new-privileges" not in run_call
    assert ["network", "connect", "bridge", "task-name"] in docker.calls
    assert [
        "exec",
        "--user",
        "root",
        "task-name",
        "chmod",
        "600",
        "/tmp/pb-codex-home/auth.json",
    ] in docker.calls
    assert [
        "exec",
        "--user",
        "root",
        "task-name",
        "chmod",
        "0777",
        "/workspace",
    ] in docker.calls
    sandbox_calls = [call for call in docker.calls if "sandbox" in call]
    assert len(sandbox_calls) == 3
    assert all(call[call.index("--user") + 1] == "root" for call in sandbox_calls)
    assert any(
        "/tmp/pb-codex-home/auth.json" in call and "!" in call for call in sandbox_calls
    )
    assert any(
        any("id -u agent" in argument for argument in call)
        for call in sandbox_calls
    )


def test_chatgpt_auth_checks_and_serial_worker_requirement(tmp_path: Path) -> None:
    runtime = RuntimeConfig.from_env(
        {
            "PB_PROJECT_ROOT": str(tmp_path),
            "PB_OPENAI_AUTH_PATH": str(tmp_path / "auth.json"),
        }
    )
    with pytest.raises(ValueError, match="./pb login"):
        require_chatgpt_auth(runtime)

    (tmp_path / "auth.json").write_text("{}")
    with pytest.raises(ValueError, match="refreshable ChatGPT session"):
        require_chatgpt_auth(runtime)

    (tmp_path / "auth.json").write_text(
        '{"auth_mode":"chatgpt","tokens":{"refresh_token":"test-only"}}'
    )
    require_chatgpt_auth(runtime)
    with (
        chatgpt_auth_lock(runtime),
        pytest.raises(ValueError, match="already being used"),
        chatgpt_auth_lock(runtime),
    ):
        pass
    with pytest.raises(ValueError, match="requires --workers 1"):
        run_inference(
            [{"instance_id": "owner__repo.abc1234"}],
            tmp_path / "run",
            _chatgpt_profile(),
            runtime,
            InferenceOptions(workers=2),
        )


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


def test_start_task_creates_isolated_kimi_directories() -> None:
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
        "kimi",
    )

    assert [
        "exec",
        "--user",
        "agent",
        "task-name",
        "mkdir",
        "-p",
        "/tmp/pb-kimi-home",
    ] in docker.calls
    assert [
        "exec",
        "--user",
        "agent",
        "task-name",
        "mkdir",
        "-p",
        "/tmp/pb-kimi-home/empty-skills",
        "/tmp/pb-kimi-user-home",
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
        kwargs["env"]["PROGRAMBENCH_DOCKER_ORG"] == "registry.example.com/programbench"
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
