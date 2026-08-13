from pb_runner.eval_docker import docker_command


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
