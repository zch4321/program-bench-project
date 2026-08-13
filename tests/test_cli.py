import pytest

from pb_runner.cli import build_parser


def test_eval_docker_memory_defaults_from_environment(monkeypatch) -> None:
    monkeypatch.setenv("PB_EVAL_DOCKER_MEMORY", "6G")

    args = build_parser().parse_args(["eval", "example-run"])

    assert args.eval_docker_memory == "6g"


def test_eval_docker_memory_rejects_invalid_value() -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args(
            ["eval", "example-run", "--eval-docker-memory", "unlimited"]
        )


def test_eval_live_defaults_from_environment_and_can_be_overridden(monkeypatch) -> None:
    monkeypatch.setenv("PB_EVAL_LIVE", "0")

    assert not build_parser().parse_args(["eval", "example-run"]).eval_live
    assert build_parser().parse_args(
        ["eval", "example-run", "--eval-live"]
    ).eval_live
    assert not build_parser().parse_args(
        ["eval", "example-run", "--no-eval-live"]
    ).eval_live
