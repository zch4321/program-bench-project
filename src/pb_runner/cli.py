from __future__ import annotations

import argparse
import importlib.metadata
import json
import os
import re
import sys
from dataclasses import replace
from pathlib import Path

from dotenv import load_dotenv

from pb_runner.config import ConfigError, RuntimeConfig, load_profile
from pb_runner.docker_cli import DockerClient
from pb_runner.runner import (
    InferenceOptions,
    create_run_dir,
    evaluate_run,
    require_chatgpt_auth,
    run_inference,
    select_instances,
)


def _docker_memory_limit(value: str) -> str:
    normalized = value.strip().lower()
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([bkmg]?)", normalized)
    if match is None or float(match.group(1)) <= 0:
        raise argparse.ArgumentTypeError(
            "must be a positive Docker memory size, for example 4g or 512m"
        )
    return normalized


def _env_enabled(name: str, default: bool = True) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() not in {"0", "false", "no", "off"}


def _default_models_path(runtime: RuntimeConfig) -> Path:
    if configured := os.environ.get("PB_MODELS_CONFIG"):
        return Path(configured)
    local = runtime.project_root / "configs" / "models.yaml"
    if local.exists():
        return local
    return runtime.project_root / "configs" / "models.example.yaml"


def _add_selection(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--instance", action="append", default=[], help="Exact instance id; repeatable"
    )
    parser.add_argument(
        "--filter", default="", help="Regular expression matched against instance ids"
    )
    parser.add_argument(
        "--slice", dest="slice_spec", default="", help="Python slice, for example 0:5"
    )
    parser.add_argument(
        "--shuffle",
        action="store_true",
        help="Deterministically shuffle before slicing",
    )


def _add_inference(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--profile", default="sol", help="Model profile name")
    parser.add_argument(
        "--harness",
        choices=("codex", "dsh", "kimi"),
        default="codex",
        help="Agent harness used for inference (default: codex)",
    )
    parser.add_argument("--models", type=Path, help="Model profile YAML")
    parser.add_argument("--run-name", help="Name under the configured runs directory")
    parser.add_argument("--output", type=Path, help="Explicit run directory")
    parser.add_argument(
        "--workers", type=int, default=1, help="Concurrent inference containers"
    )
    parser.add_argument(
        "--wall-time", type=int, help="Per-instance wall-time limit in seconds"
    )
    parser.add_argument("--cpus", type=float, help="CPU limit per inference container")
    parser.add_argument(
        "--memory", help="Memory limit per inference container, for example 60g"
    )
    parser.add_argument(
        "--redo",
        action="store_true",
        help="Re-run completed instances; old output is backed up",
    )
    parser.add_argument(
        "--keep-containers",
        action="store_true",
        help="Keep task/proxy containers for debugging",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Explicitly run the complete benchmark (required when no selection is given)",
    )
    _add_selection(parser)


def _add_evaluation(
    parser: argparse.ArgumentParser, include_run_dir: bool = True
) -> None:
    if include_run_dir:
        parser.add_argument(
            "run_dir", type=Path, help="Run directory containing submissions"
        )
    parser.add_argument(
        "--eval-workers", type=int, default=1, help="Instances evaluated in parallel"
    )
    parser.add_argument(
        "--branch-workers",
        type=int,
        default=1,
        help="Test branches per instance in parallel",
    )
    parser.add_argument(
        "--eval-docker-cpus", type=int, default=10, help="CPUs per evaluation container"
    )
    parser.add_argument(
        "--eval-docker-memory",
        type=_docker_memory_limit,
        default=os.environ.get("PB_EVAL_DOCKER_MEMORY", "4g"),
        help="Hard memory limit per evaluation container, including swap (default: 4g)",
    )
    parser.add_argument(
        "--eval-live",
        action=argparse.BooleanOptionalAction,
        default=_env_enabled("PB_EVAL_LIVE"),
        help="Stream evaluation stage, compile, and test output (default: enabled)",
    )
    parser.add_argument(
        "--force-eval",
        action="store_true",
        help="Overwrite existing evaluation results",
    )


def _runtime_from_args(args: argparse.Namespace) -> RuntimeConfig:
    runtime = RuntimeConfig.from_env()
    changes = {}
    if getattr(args, "wall_time", None) is not None:
        if args.wall_time <= 0:
            raise ValueError("--wall-time must be positive")
        changes["wall_time_seconds"] = args.wall_time
    if getattr(args, "cpus", None) is not None:
        if args.cpus <= 0:
            raise ValueError("--cpus must be positive")
        changes["docker_cpus"] = args.cpus
    if getattr(args, "memory", None) is not None:
        changes["docker_memory"] = args.memory
    return replace(runtime, **changes)


def _resolve_run_dir(path: Path) -> Path:
    if path.is_absolute():
        return path
    runtime = RuntimeConfig.from_env()
    parts = path.parts[1:] if path.parts and path.parts[0] == "runs" else path.parts
    return (runtime.output_root.joinpath(*parts)).resolve()


def _run_infer_command(args: argparse.Namespace) -> tuple[Path, int]:
    runtime = _runtime_from_args(args)
    if args.workers < 1:
        raise ValueError("--workers must be at least 1")
    if not args.all and not (args.instance or args.filter or args.slice_spec):
        raise ValueError(
            "Refusing to launch all ProgramBench tasks implicitly. Select tasks with "
            "--instance/--filter/--slice, or pass --all explicitly."
        )
    profile = load_profile(args.models or _default_models_path(runtime), args.profile)
    instances = select_instances(
        instance_ids=args.instance,
        filter_spec=args.filter,
        slice_spec=args.slice_spec,
        shuffle=args.shuffle,
    )
    run_dir = create_run_dir(runtime, profile, args.run_name, args.output)
    results = run_inference(
        instances,
        run_dir,
        profile,
        runtime,
        InferenceOptions(
            workers=args.workers,
            redo=args.redo,
            keep_containers=args.keep_containers,
            harness=args.harness,
        ),
    )
    summary = {
        "run_dir": str(run_dir),
        "counts": {
            status: sum(result.status == status for result in results)
            for status in sorted({result.status for result in results})
        },
        "results": [result.__dict__ for result in results],
    }
    (run_dir / "inference-summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n"
    )
    print(json.dumps(summary["counts"], sort_keys=True))
    return run_dir, int(any(result.status == "failed" for result in results))


def _doctor(args: argparse.Namespace) -> int:
    runtime = RuntimeConfig.from_env()
    failures: list[str] = []
    try:
        info = DockerClient().info()
        architecture = str(info.get("Architecture", "unknown"))
        print(f"Docker: ok ({info.get('ServerVersion', 'unknown')}, {architecture})")
        if architecture not in {"amd64", "x86_64"}:
            failures.append(
                "ProgramBench task images require a Linux amd64 Docker daemon"
            )
    except Exception as exc:  # noqa: BLE001 - doctor reports every Docker startup/decoding failure
        failures.append(f"Docker is unavailable: {exc}")
        info = {}

    for label, path in (
        ("prompt", runtime.prompt_path),
        ("task Dockerfile", runtime.task_dockerfile),
    ):
        if path.exists():
            print(f"{label}: ok ({path})")
        else:
            failures.append(f"Missing {label}: {path}")

    if info:
        docker = DockerClient()
        for label, image in (
            ("Codex assets", runtime.codex_asset_image),
            ("DeepSeek Harness assets", runtime.dsh_asset_image),
            ("Kimi Code assets", runtime.kimi_asset_image),
            ("Model proxy", runtime.proxy_image),
        ):
            if docker.image_exists(image):
                print(f"{label}: ok ({image})")
            else:
                failures.append(f"Missing image {image}; run ./pb setup")

    installed = importlib.metadata.version("programbench")
    print(f"ProgramBench: {installed}")
    if installed != runtime.programbench_version:
        failures.append(
            f"ProgramBench version mismatch: configured {runtime.programbench_version}, installed {installed}"
        )

    if args.profile:
        try:
            profile = load_profile(
                args.models or _default_models_path(runtime), args.profile
            )
            print(f"Model profile: ok ({profile.name} -> {profile.model})")
            if profile.auth_mode == "chatgpt":
                require_chatgpt_auth(runtime)
                print("OpenAI login: ok (persistent Docker volume)")
        except ConfigError as exc:
            failures.append(str(exc))
        except ValueError as exc:
            failures.append(str(exc))

    for failure in failures:
        print(f"ERROR: {failure}", file=sys.stderr)
    return int(bool(failures))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pb-runner",
        description="Run agent harnesses against ProgramBench cleanroom tasks and evaluate submissions.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    doctor = subparsers.add_parser(
        "doctor", help="Check Docker, images, files, and optional credentials"
    )
    doctor.add_argument(
        "--profile", help="Also validate this model profile and its credentials"
    )
    doctor.add_argument("--models", type=Path, help="Model profile YAML")

    listing = subparsers.add_parser("list", help="List selected ProgramBench instances")
    _add_selection(listing)

    infer = subparsers.add_parser(
        "infer", help="Run agent inference and package submissions"
    )
    _add_inference(infer)

    evaluate = subparsers.add_parser(
        "eval", help="Evaluate an existing run with ProgramBench"
    )
    _add_evaluation(evaluate)

    full_run = subparsers.add_parser(
        "run", help="Run inference, then official ProgramBench evaluation"
    )
    _add_inference(full_run)
    _add_evaluation(full_run, include_run_dir=False)
    return parser


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "doctor":
            return _doctor(args)
        if args.command == "list":
            instances = select_instances(
                instance_ids=args.instance,
                filter_spec=args.filter,
                slice_spec=args.slice_spec,
                shuffle=args.shuffle,
            )
            for instance in instances:
                print(instance["instance_id"])
            print(f"{len(instances)} instance(s)", file=sys.stderr)
            return 0
        if args.command == "infer":
            _, returncode = _run_infer_command(args)
            return returncode
        if args.command == "eval":
            if min(args.eval_workers, args.branch_workers, args.eval_docker_cpus) < 1:
                raise ValueError("evaluation worker and CPU values must be at least 1")
            return evaluate_run(
                _resolve_run_dir(args.run_dir),
                workers=args.eval_workers,
                branch_workers=args.branch_workers,
                docker_cpus=args.eval_docker_cpus,
                docker_memory=args.eval_docker_memory,
                live=args.eval_live,
                force=args.force_eval,
            )
        if args.command == "run":
            if min(args.eval_workers, args.branch_workers, args.eval_docker_cpus) < 1:
                raise ValueError("evaluation worker and CPU values must be at least 1")
            run_dir, infer_returncode = _run_infer_command(args)
            eval_returncode = evaluate_run(
                run_dir,
                workers=args.eval_workers,
                branch_workers=args.branch_workers,
                docker_cpus=args.eval_docker_cpus,
                docker_memory=args.eval_docker_memory,
                live=args.eval_live,
                force=args.force_eval,
            )
            return infer_returncode or eval_returncode
    except (ConfigError, ValueError, FileNotFoundError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
