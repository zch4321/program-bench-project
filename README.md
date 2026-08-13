# ProgramBench Agent Harness 测试工具

本仓库使用 Codex CLI 或 DeepSeek 官方 Harness 构建可复现的 ProgramBench 推理测试框架。它会把每个任务的工作目录打包成 `submission.tar.gz`，并可调用 ProgramBench 官方评测器完成评分。

推理链路如下：

```text
模型 API（Codex: Responses / DSH: Chat Completions）
                    ↑
受限代理（每次只开放所选协议，并阻止远程工具）
                    ↑
无公网出口的 Docker 内部网络
                    ↑
ProgramBench 官方 cleanroom 镜像 + 所选 harness + 无特权 `agent` 用户
```

推理端通过 `--harness codex|dsh` 选择，默认仍为 `codex`。`dsh` 使用固定版本的 DeepSeek Harness `0.1.0-rc.6` 及其官方一次性无头入口 `dsh --profile headless`；它不会启动 Web UI 或监听端口。上游目前仍标记为 developer preview，因此升级版本时应重新执行集成 smoke 和基准对照。

两个 harness 都可以正常使用本地 shell 和文件编辑工具。对于每个测试实例，本工具都会保留 harness 的原始轨迹、标准输出/错误输出、最终回复、Token 用量、代理日志、运行元数据及提交压缩包。

## 环境要求

- Linux x86_64/amd64 服务器。ProgramBench 官方镜像无法直接在 ARM、macOS 或 Windows 上运行。
- 已安装 Docker Engine 和 Compose v2 插件。
- 宿主机可以访问互联网，以便拉取镜像、调用模型 API 和下载评测数据。执行推理的任务容器本身无法访问普通公网。
- 通过 API 调用模型时不需要 GPU。

默认资源限制与已发布的基线环境一致：每个推理容器使用 20 个 CPU、60 GB 内存，最长运行 6 小时。你可以在 `.env` 中修改这些设置，也可以通过 `--cpus`、`--memory` 和 `--wall-time` 参数覆盖。每个并发 worker 都需要一份独立的资源配额。完整运行全部 200 个任务还需要大量磁盘空间，因此建议先从单个任务开始。

官方评测容器默认使用 4 GB 的硬内存上限（RAM 与 swap 合计），避免错误实现或测试耗尽宿主机内存。可通过 `.env` 中的 `PB_EVAL_DOCKER_MEMORY` 修改默认值，或使用 `--eval-docker-memory 8g` 按次覆盖。该限制作用于每个评测容器；提高 `--eval-workers` 或 `--branch-workers` 会同时增加总资源占用。大型提交如果因内存不足评测失败，应在资源允许时提高该值后重新评测。

评测默认实时显示容器启动、编译、测试准备、pytest 和镜像快照阶段，并流式转发 `compile.sh` 与测试的标准输出和错误输出。ProgramBench 仍会保存原始输出到最终的 `.eval.json`。批量并行评测时如需避免日志交错，可传入 `--no-eval-live`，或在 `.env` 中设置 `PB_EVAL_LIVE=0`。

评测默认向 ProgramBench 启用的 `pytest-rerunfailures` 追加 `--force-reruns=0`，因此失败或超时的测试只执行一次。这样可以避免重跑与 `pytest-timeout` 组合时第二次执行失去超时保护；整个测试分支的恢复重试逻辑不受影响。

## 快速开始

创建本地配置文件：

```bash
cp .env.example .env
cp configs/models.example.yaml configs/models.yaml
```

把 API Key 填入 `.env`，不要提交该文件。然后构建三个本地镜像并检查安装情况：

```bash
./pb setup
./pb doctor --profile sol
```

运行典型的 `hyperfine` 实例并进行评测：

```bash
./pb run \
  --profile sol \
  --instance sharkdp__hyperfine.327d5f4 \
  --run-name sol-hyperfine \
  --eval-workers 1
```

使用同一个 DeepSeek v4 profile 对照两个 harness：

```bash
./pb run \
  --harness codex \
  --profile deepseek-v4-pro \
  --instance sharkdp__hyperfine.327d5f4 \
  --run-name v4-pro-codex-hyperfine

./pb run \
  --harness dsh \
  --profile deepseek-v4-pro \
  --instance sharkdp__hyperfine.327d5f4 \
  --run-name v4-pro-dsh-hyperfine
```

两次运行应保持 profile、任务选择、提示词、资源和评测参数一致。Harness 自己的系统提示和工具集正是需要测量的变量；DSH 的会话标题模型调用已禁用，避免为无头评测额外消耗一次请求。

运行结果会保存在宿主机的 `runs/sol-hyperfine/` 目录中。

### 自定义任务镜像仓库

如果 Docker Hub 连接不稳定，可以先在云厂商容器镜像服务中创建远程代理仓库，或把任务镜像同步到自己的仓库，然后在 `.env` 中指定相应命名空间：

```dotenv
PROGRAMBENCH_DOCKER_ORG=registry.example.com/programbench
```

该配置会同时作用于推理准备和官方评测，生成的镜像地址类似：

```text
registry.example.com/programbench/sharkdp_1776_hyperfine.327d5f4:task_cleanroom_v6
```

默认值仍为 Docker Hub 上的官方命名空间 `programbench`。公共镜像站可能只允许白名单中的仓库；配置前请先用完整地址执行一次 `docker pull`，确认目标 ProgramBench 镜像确实可以下载。

如需把耗时较长的推理和评测拆开执行：

```bash
./pb infer \
  --profile sol \
  --instance sharkdp__hyperfine.327d5f4 \
  --run-name sol-hyperfine

./pb eval sol-hyperfine \
  --eval-workers 1 \
  --branch-workers 1 \
  --eval-docker-cpus 1 \
  --eval-docker-memory 4g
```

已有提交会被自动跳过。传入 `--redo` 可以重新运行；旧的实例目录会被重命名保留，而不是直接删除。

## 上传到服务器

上传仓库时排除本地密钥和已生成的运行结果，然后在服务器上创建 `.env`：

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

填写服务器上的 `.env`，然后运行 `./pb setup` 和 `./pb doctor --profile sol`。不要在聊天中发送私钥或密码。如果希望远程完成部署，请提供本机 SSH 配置中已经可用的主机别名；也可以提供主机地址、用户名、端口和本地私钥路径。同时请说明是否允许安装 Docker，以及准备先测试哪个模型配置。

## 选择测试任务

```bash
# 查看全部官方测试实例
./pb list

# 使用正则表达式筛选
./pb list --filter '^sharkdp__'

# 按官方顺序运行前五个任务
./pb infer --profile sol --slice 0:5 --run-name sol-first-five

# 并行推理（资源用量会随 worker 数量成倍增加）
./pb infer --profile sol --slice 0:5 --workers 2 --run-name sol-first-five

# 完整基准测试必须显式确认成本和执行范围
./pb infer --profile sol --all --workers 2 --run-name sol-full
```

比较不同模型或 harness 时，请确保两边使用完全相同的任务选择、提示词、对应 harness 版本、资源限制和推理设置。

## 模型配置

模型配置位于 `configs/models.yaml`。随附模板中定义了以下配置：

- `sol`
- `kimi-k3`
- `deepseek-v4-flash`
- `deepseek-v4-pro`

Codex 自定义模型提供方要求 OpenAI Responses 协议。DeepSeek Harness 使用官方 DeepSeek Chat Completions 协议。`base_url` 配置 Responses 端点；如果同一个地址也提供 `/chat/completions`，DSH 会直接复用它，否则通过可选的 `chat_base_url` 指定 Chat Completions 地址。两种协议都经过任务专属的受限代理，模型凭证不会进入任务容器。

配置示例：

```yaml
profiles:
  my-model:
    model: provider-model-id
    base_url: https://responses-adapter.example/v1
    chat_base_url: https://chat-api.example/v1  # 仅 DSH 需要，可省略
    api_key_env: MY_MODEL_API_KEY
    reasoning_effort: high
    reasoning_summary: none
```

`reasoning_effort` 可设置为 `minimal`、`low`、`medium`、`high`、`xhigh` 或 `max`。具体等级是否生效取决于所选模型及协议适配器是否支持；当前 DSH thinking 模式只接受 `high` 或 `max`，未填写时使用 `high`。

把 `MY_MODEL_API_KEY` 添加到 `.env`。运行器会读取该文件，但不会把它复制到任务镜像或输出目录中。

可选配置字段包括：

- `context_window`
- `supports_reasoning_summaries`
- `service_tier`
- `auth_header` 和 `auth_scheme`
- `chat_base_url`：DSH 使用的 Chat Completions 地址；默认复用 `base_url`
- `headers` 和 `headers_from_env`
- `query_params`
- `codex_config`：额外的 Codex TOML 配置项

API Key 只会传递给受限代理，不会进入任务容器。运行元数据中仅记录保存 API Key 的环境变量名称。

## 输出目录结构

```text
runs/<run-name>/
├── run.json
├── prompt.md
├── inference-summary.json
└── <instance-id>/
    ├── submission.tar.gz
    ├── <instance-id>.codex.jsonl
    ├── <instance-id>.codex.stderr.log
    ├── <instance-id>.dsh.stdout.log      # 使用 DSH 时
    ├── <instance-id>.dsh.stderr.log      # 使用 DSH 时
    ├── dsh-sessions/                     # 使用 DSH 时，原始 JSONL 轨迹
    ├── final.txt
    ├── metadata.json
    ├── proxy.log
    └── <instance-id>.eval.json       # 评测完成后生成
```

最终分数以 `programbench info` 的输出为准；官方评测成功完成后，`./pb eval` 会自动调用该命令。

## 可复现性与隔离措施

- 默认固定使用 ProgramBench `1.2.4`、Codex CLI `0.147.0` 和 DeepSeek Harness `0.1.0-rc.6`。
- 推理使用官方 `task_cleanroom_v6` 镜像，并以移除了 `SYS_PTRACE` 权限的无特权 `agent` 用户运行。
- 每个任务都有独立的 Docker `--internal` 网络。唯一同时连接内外网络的是一个只读代理：Codex 运行时仅接受 Responses 路径，DSH 运行时仅接受 Chat Completions 路径，并且只会把请求转发到一个固定的上游 URL。
- Codex 网页搜索和子代理功能均被禁用；用户配置及规则不会加载；会话为临时会话；完整 JSONL 运行轨迹会被保存。
- DSH 使用官方 headless profile 和原生工具模式，关闭网页搜索、遥测和标题模型调用；会话以可直接读取的 JSONL 保存，元数据汇总主代理和子代理的 token 用量。
- `submission.tar.gz` 由任务容器内的 `agent` 用户创建，并排除参考程序 `./executable`、`.git` 和 Codex 状态文件。

仅在调试时使用 `--keep-containers`。该选项会保留代理容器，而代理容器的环境变量中包含所选上游服务的凭证；调试结束后请及时删除它。

官方参考资料：

- [ProgramBench 使用指南](https://github.com/facebookresearch/ProgramBench/blob/main/docs/README.md)
- [DeepSeek Harness CLI 与无头模式](https://github.com/deepseek-ai/deepseek-harness/blob/master/apps/cli/README.md)
- [DeepSeek Harness 命令行参考](https://github.com/deepseek-ai/deepseek-harness/blob/master/apps/cli/reference/README.md)
- [DeepSeek 官方 LLM adapter](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/llm/llm-deepseek/README.md)
- [Codex 非交互模式](https://learn.chatgpt.com/docs/non-interactive-mode)
- [Codex 自定义模型提供方](https://learn.chatgpt.com/docs/config-file/config-advanced#custom-model-providers)
