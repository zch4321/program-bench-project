import io
import os
import sys

from pb_runner.eval_docker import docker_command, live_operation, run_streaming


def test_docker_run_gets_hard_memory_limit() -> None:
    assert docker_command(
        ["run", "-d", "image", "sleep", "2h"], memory="4g"
    ) == [
        "docker",
        "run",
        "--memory",
        "4g",
        "--memory-swap",
        "4g",
        "-d",
        "image",
        "sleep",
        "2h",
    ]


def test_non_run_docker_commands_are_unchanged() -> None:
    assert docker_command(["cp", "source", "container:/target"], memory="4g") == [
        "docker",
        "cp",
        "source",
        "container:/target",
    ]


def test_custom_docker_executable_is_preserved() -> None:
    assert docker_command(
        ["run", "image"], memory="2g", executable="/usr/local/bin/docker-real"
    )[:4] == [
        "/usr/local/bin/docker-real",
        "run",
        "--memory",
        "2g",
    ]


def test_programbench_test_reruns_are_disabled() -> None:
    args = [
        "exec",
        "container123",
        "bash",
        "-lc",
        (
            'export PYTEST_ADDOPTS="$PYTEST_ADDOPTS --reruns=2 --reruns-delay=1" '
            "&& chmod +x ./eval/run.sh && ./eval/run.sh"
        ),
    ]

    command = docker_command(args, memory="4g")

    assert (
        command[-1]
        == 'export PYTEST_ADDOPTS="$PYTEST_ADDOPTS --reruns=2 --force-reruns=0 '
        '--reruns-delay=1" && chmod +x ./eval/run.sh && ./eval/run.sh'
    )


def test_force_reruns_is_only_added_when_rerun_plugin_is_active() -> None:
    args = [
        "exec",
        "container123",
        "bash",
        "-lc",
        "chmod +x ./eval/run.sh && ./eval/run.sh",
    ]

    assert docker_command(args, memory="4g") == ["docker", *args]


def test_live_operation_identifies_eval_stages() -> None:
    assert live_operation(
        ["exec", "-w", "/workspace", "abc123456789", "bash", "-lc", "./compile.sh"]
    ) == ("compile", "abc123456789")
    assert live_operation(
        [
            "exec",
            "-w",
            "/workspace",
            "def123456789",
            "bash",
            "-lc",
            "chmod +x ./eval/run.sh && ./eval/run.sh",
        ]
    ) == ("tests", "def123456789")
    assert live_operation(["cp", "source", "container:/target"]) is None


def test_streaming_tees_output_without_changing_captured_bytes() -> None:
    captured_stdout = io.BytesIO()
    captured_stderr = io.BytesIO()
    live_stdout = io.BytesIO()
    live_stderr = io.BytesIO()

    returncode = run_streaming(
        [
            sys.executable,
            "-c",
            "import sys; print('stdout-line'); print('stderr-line', file=sys.stderr)",
        ],
        operation=("tests", "container123"),
        captured_stdout=captured_stdout,
        captured_stderr=captured_stderr,
        live_stdout=live_stdout,
        live_stderr=live_stderr,
    )

    assert returncode == 0
    assert captured_stdout.getvalue() == f"stdout-line{os.linesep}".encode()
    assert captured_stderr.getvalue() == f"stderr-line{os.linesep}".encode()
    assert live_stdout.getvalue() == captured_stdout.getvalue()
    assert b"[pb eval:tests container123] started" in live_stderr.getvalue()
    assert captured_stderr.getvalue() in live_stderr.getvalue()
    assert b"finished (exit 0," in live_stderr.getvalue()
