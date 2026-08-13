# ProgramBench + Codex CLI harness

This repository runs Codex CLI as a reproducible ProgramBench inference harness,
packages each workspace as `submission.tar.gz`, and can invoke the official
ProgramBench evaluator.

The inference boundary is:

```text
Responses API
     ^
restricted proxy (only Responses paths; remote tools blocked)
     ^
internal Docker network with no public egress
     ^
official ProgramBench cleanroom image + Codex CLI + unprivileged `agent` user
```

Codex receives the normal local shell/editing tools. Its JSONL event stream,
stderr, final message, token usage, proxy log, metadata, and submission archive
are retained for every instance.

## Requirements

- Linux x86_64/amd64 server. ProgramBench's official images do not run natively
  on ARM, macOS, or Windows.
- Docker Engine with the Compose v2 plugin.
- Internet access on the host for pulling images, model API calls, and evaluation
  test blobs. Inference task containers themselves have no general internet.
- No GPU is needed when models are accessed by API.

The defaults mirror the published baseline envelope: 20 CPUs, 60 GB memory, and
a six-hour wall-time limit per inference container. Override these in `.env` or
with `--cpus`, `--memory`, and `--wall-time`. Each concurrent worker needs its own
resource allocation. Running all 200 tasks also requires substantial disk space,
so start with one task.

## Quick start

Create local configuration files:

```bash
cp .env.example .env
cp configs/models.example.yaml configs/models.yaml
```

Put API keys in `.env`. Do not commit that file. Then build the three local
images and check the installation:

```bash
./pb setup
./pb doctor --profile sol
```

Run the typical `hyperfine` instance and evaluate it:

```bash
./pb run \
  --profile sol \
  --instance sharkdp__hyperfine.327d5f4 \
  --run-name sol-hyperfine \
  --eval-workers 1
```

Results appear on the host under `runs/sol-hyperfine/`.

To separate the expensive inference and evaluation stages:

```bash
./pb infer \
  --profile sol \
  --instance sharkdp__hyperfine.327d5f4 \
  --run-name sol-hyperfine

./pb eval sol-hyperfine
```

Existing submissions are skipped. Pass `--redo` to run them again; the previous
instance directory is renamed rather than deleted.

## Uploading to a server

Upload the repository without local secrets or generated runs, then create the
server-side `.env` there:

```bash
rsync -az \
  --exclude '.git' \
  --exclude '.env' \
  --exclude '.venv' \
  --exclude 'configs/models.yaml' \
  --exclude 'runs' \
  ./ user@server:~/programbench-codex/

ssh user@server
cd ~/programbench-codex
cp .env.example .env
cp configs/models.example.yaml configs/models.yaml
```

Fill the server's `.env`, then run `./pb setup` and `./pb doctor --profile sol`.
Do not send a private key or password in chat. If you want this repository set up
remotely, provide an SSH host already available through your local SSH config (or
the host, user, port, and path to a local key), plus whether Docker may be
installed and which model profile should be tested first.

## Selecting tasks

```bash
# Browse all official instances
./pb list

# Regex selection
./pb list --filter '^sharkdp__'

# First five tasks in the official ordering
./pb infer --profile sol --slice 0:5 --run-name sol-first-five

# Parallel inference (resource usage multiplies by the worker count)
./pb infer --profile sol --slice 0:5 --workers 2 --run-name sol-first-five

# The complete benchmark requires an explicit cost/scope acknowledgement
./pb infer --profile sol --all --workers 2 --run-name sol-full
```

Use the exact same selection, prompt, Codex version, resource limits, and
reasoning settings for every model comparison.

## Model profiles

Profiles live in `configs/models.yaml`. The included template defines:

- `sol`
- `kimi-k3`
- `deepseek-v4-flash`
- `deepseek-v4-pro`

Codex custom providers currently require the OpenAI Responses protocol. The Kimi
and DeepSeek profile URLs must therefore point to endpoints or adapters that
implement Responses, including streaming and Codex tool-call items. A Chat
Completions-compatible URL alone is not sufficient.

Example profile:

```yaml
profiles:
  my-model:
    model: provider-model-id
    base_url: https://responses-adapter.example/v1
    api_key_env: MY_MODEL_API_KEY
    reasoning_effort: high
    reasoning_summary: none
```

Add `MY_MODEL_API_KEY` to `.env`; the runner loads that file without copying it
into either the task image or the output directory.

Optional profile fields are:

- `context_window`
- `supports_reasoning_summaries`
- `service_tier`
- `auth_header` and `auth_scheme`
- `headers` and `headers_from_env`
- `query_params`
- `codex_config` for additional Codex TOML overrides

API keys are passed to the restricted proxy, not to the task container. Run
metadata contains only the API-key environment variable name.

## Output layout

```text
runs/<run-name>/
├── run.json
├── prompt.md
├── inference-summary.json
└── <instance-id>/
    ├── submission.tar.gz
    ├── <instance-id>.codex.jsonl
    ├── <instance-id>.codex.stderr.log
    ├── final.txt
    ├── metadata.json
    ├── proxy.log
    └── <instance-id>.eval.json       # after evaluation
```

`programbench info` is the source of truth for the final score; `./pb eval`
invokes it after a successful official evaluation.

## Reproducibility and isolation

- ProgramBench is pinned to `1.2.4` and Codex CLI to `0.147.0` by default.
- Inference uses official `task_cleanroom_v6` images and the unprivileged
  `agent` user with `SYS_PTRACE` removed.
- Each task gets a dedicated Docker `--internal` network. The only dual-homed
  container is a read-only proxy that accepts `/responses` and
  `/responses/compact`, rejects hosted/web tools, and forwards to one fixed
  upstream URL.
- Codex web search and subagents are disabled, user configuration and rules are
  ignored, sessions are ephemeral, and the complete JSONL trajectory is saved.
- `submission.tar.gz` is created inside the task as `agent`; the reference
  `./executable`, `.git`, and Codex state are excluded.

Use `--keep-containers` only for debugging. It retains a proxy container whose
environment contains the selected upstream credential; remove it when finished.

Official references:

- [ProgramBench usage guide](https://github.com/facebookresearch/ProgramBench/blob/main/docs/README.md)
- [Codex non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode)
- [Codex custom model providers](https://learn.chatgpt.com/docs/config-file/config-advanced#custom-model-providers)
