# ProgramBench Agent Harness 测试工具

本仓库使用 Codex CLI、DeepSeek 官方 Harness 或 Kimi Code CLI 构建可复现的 ProgramBench 推理测试框架。它会把每个任务的工作目录打包成 `submission.tar.gz`，并可调用 ProgramBench 官方评测器完成评分。

支持以下推理链路：

```text
Codex + API Key：Responses API → 受限代理 → 内部网络中的 cleanroom
DSH   + API Key：Chat Completions → 受限代理 → 内部网络中的 cleanroom
Kimi  + API Key：Chat Completions → 受限代理 → 内部网络中的 cleanroom

Codex + ChatGPT 登录：原生 OpenAI 通道 → cleanroom 中的 Codex 父进程
                                             └─ 沙箱化命令：无公网、禁止读取登录目录
```

推理端通过 `--harness codex|dsh|kimi` 选择，默认仍为 `codex`。`dsh` 使用固定版本的 DeepSeek Harness `0.1.0-rc.6` 及其官方一次性无头入口 `dsh --profile headless`。`kimi` 使用固定版本的 Kimi Code `0.36.0` 和官方一次性无头入口 `kimi -p --output-format stream-json`。两者都不会启动 Web UI 或监听端口；升级 harness 版本时应重新执行集成 smoke 和基准对照。

三个 harness 都可以正常使用本地 shell 和文件编辑工具。Kimi 还会直接提供 `Read`、`Write`、`Edit`、`Grep`、`Glob` 等原生工具。对于每个测试实例，本工具都会保留 harness 的原始轨迹、标准输出/错误输出、最终回复、Token 用量、运行元数据及提交压缩包；API Key 模式还会保留代理日志。ChatGPT 登录只支持 Codex harness。

## 环境要求

- Linux x86_64/amd64 服务器。ProgramBench 官方镜像无法直接在 ARM、macOS 或 Windows 上运行。
- 已安装 Docker Engine 和 Compose v2 插件。
- ChatGPT 登录模式需要 Docker daemon 允许 `--cap-add` 以及 seccomp/AppArmor 安全选项；普通 rootful Docker 可用，受限的 rootless Docker 或托管容器环境可能无法启动内层 bubblewrap，运行前探针会明确失败。
- 宿主机可以访问互联网，以便拉取镜像、调用模型服务和下载评测数据。API Key 模式下任务容器只有内部网络；ChatGPT 登录模式下 Codex 父进程可以连接 OpenAI，但模型执行的 shell 命令仍被沙箱禁止联网。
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

构建本地镜像：

```bash
./pb setup
```

### 使用 ChatGPT 订阅登录

在服务器终端执行登录。默认使用适合无界面服务器的设备码流程，按终端提示在浏览器中打开网址并输入验证码：

```bash
./pb login
./pb login status
./pb doctor --profile openai-login
```

设备码登录需要在 ChatGPT 的安全设置或组织工作区设置中启用。如果登录态失效，重新执行 `./pb login`；需要清除登录态时执行 `./pb logout`。

登录凭证以文件形式保存在名为 `programbench-codex-openai-auth` 的 Docker volume 中，不会写入仓库、`runs/` 或提交包。可以在 `.env` 中用 `PB_OPENAI_AUTH_VOLUME` 修改 volume 名称。请把该 volume 中的 `auth.json` 当作密码；`docker compose down -v` 会删除它。

这条链路适合你自己控制的私有服务器。OpenAI 官方仍建议大多数无人值守自动化优先使用 API Key；只有确实需要 ChatGPT 订阅额度或工作区权限时才使用持久化登录态。推理运行期间不要执行 `./pb login` 或 `./pb logout`。

运行典型的 `hyperfine` 实例并进行评测：

```bash
./pb run \
  --profile openai-login \
  --instance sharkdp__hyperfine.327d5f4 \
  --run-name openai-login-hyperfine \
  --eval-workers 1
```

运行结果会保存在宿主机的 `runs/openai-login-hyperfine/` 目录中。为避免多个 Codex 进程同时刷新同一份 `auth.json`，ChatGPT 登录模式强制使用 `--workers 1`，运行器也会锁定该登录 volume，阻止另一条推理命令同时使用它；此外不允许 `--keep-containers`。

测试 Luna 时使用模板中的 `luna-login` profile：

```bash
./pb doctor --profile luna-login

./pb run \
  --harness codex \
  --profile luna-login \
  --instance sharkdp__hyperfine.327d5f4 \
  --run-name luna-hyperfine \
  --eval-workers 1
```

### 使用 API Key

把所需 API Key 填入 `.env`，不要提交该文件，然后检查对应 profile：

```bash
./pb doctor --profile sol
```

运行时把上例中的 profile 和 run name 换成 API Key 配置即可：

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

Kimi K3 不需要 Responses 适配器，直接使用 Kimi Code harness 和官方 coding API：

```bash
./pb doctor --profile kimi-k3

./pb run \
  --harness kimi \
  --profile kimi-k3 \
  --instance sharkdp__hyperfine.327d5f4 \
  --run-name kimi-k3-hyperfine
```

Kimi 的 `reasoning_effort: max` 会原样传给 K3。`minimal/low` 会映射为 `low`，`medium/high` 映射为 `high`，`xhigh/max` 映射为 `max`。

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

填写服务器上的 `.env`，然后运行 `./pb setup`。使用 ChatGPT 订阅时继续执行 `./pb login` 和 `./pb doctor --profile openai-login`；使用 API Key 时执行对应 profile 的 doctor 命令。不要在聊天中发送私钥、密码或 `auth.json`。如果希望远程完成部署，请提供本机 SSH 配置中已经可用的主机别名；也可以提供主机地址、用户名、端口和本地私钥路径。同时请说明是否允许安装 Docker，以及准备先测试哪个模型配置。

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

- `openai-login`
- `luna-login`
- `sol`
- `kimi-k3`
- `deepseek-v4-flash`
- `deepseek-v4-pro`

`openai-login` 和 `luna-login` 使用 ChatGPT 登录态及 Codex 原生 OpenAI 提供方，不需要 `base_url` 或 `api_key_env`：

```yaml
profiles:
  openai-login:
    auth: chatgpt
    model: gpt-5.6-sol
    reasoning_effort: high
    reasoning_summary: none

  luna-login:
    auth: chatgpt
    model: gpt-5.6-luna
    reasoning_effort: max
    reasoning_summary: none
```

如果你的 `configs/models.yaml` 是从旧版本保留下来的，请把所需的登录 profile 手动加入该文件；不要为了加入它而覆盖已经填写好的 Kimi 或 DeepSeek 配置。

旧版 Kimi profile 指向 Responses 适配器，切换到 Kimi Code harness 前请把本机未纳入 Git 的 `configs/models.yaml` 中对应部分改为：

```yaml
  kimi-k3:
    model: k3
    base_url: https://api.kimi.com/coding/v1
    api_key_env: KIMI_API_KEY
    reasoning_effort: max
    reasoning_summary: none
    context_window: 1048576
```

其余配置默认使用 `auth: api_key`。Codex 自定义模型提供方要求 OpenAI Responses 协议；DeepSeek Harness 和 Kimi Code 使用 Chat Completions 协议。`base_url` 是默认上游地址：Codex 要求它提供 Responses；DSH/Kimi 会优先使用可选的 `chat_base_url`，未填写时直接复用 `base_url`。两种协议都经过任务专属的受限代理，模型凭证不会进入任务容器。仅兼容 Chat Completions 的 URL 不能用于 Codex harness，但可以直接用于 DSH 或 Kimi harness。

配置示例：

```yaml
profiles:
  my-model:
    model: provider-model-id
    base_url: https://responses-adapter.example/v1
    chat_base_url: https://chat-api.example/v1  # DSH/Kimi 可用，可省略
    api_key_env: MY_MODEL_API_KEY
    reasoning_effort: high
    reasoning_summary: none
```

`reasoning_effort` 可设置为 `minimal`、`low`、`medium`、`high`、`xhigh` 或 `max`。具体等级是否生效取决于所选模型及协议适配器是否支持；当前 DSH thinking 模式只接受 `high` 或 `max`，未填写时使用 `high`。Kimi Code 会转换为 `low`、`high` 或 `max`，未填写时使用 `max`。

把 `MY_MODEL_API_KEY` 添加到 `.env`。运行器会读取该文件，但不会把它复制到任务镜像或输出目录中。

可选配置字段包括：

- `context_window`
- `supports_reasoning_summaries`
- `service_tier`
- `auth_header` 和 `auth_scheme`
- `chat_base_url`：DSH/Kimi 使用的 Chat Completions 地址；默认复用 `base_url`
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
    ├── codex-session.json                # 当前 Codex 原生 session ID 与 rollout 路径
    ├── codex-sessions/                   # 可恢复的 Codex 原生 rollout
    ├── <instance-id>.dsh.jsonl           # 使用 DSH 时，主会话原始事件流
    ├── <instance-id>.dsh.stdout.log      # 使用 DSH 时
    ├── <instance-id>.dsh.stderr.log      # 使用 DSH 时
    ├── dsh-sessions/                     # 使用 DSH 时，原始 JSONL 轨迹
    ├── <instance-id>.kimi.jsonl          # 使用 Kimi 时，stream-json 轨迹
    ├── <instance-id>.kimi.stderr.log     # 使用 Kimi 时，思考与诊断输出
    ├── kimi-sessions/                    # 使用 Kimi 时，主/子代理 wire.jsonl
    ├── kimi-session-index.jsonl          # 使用 Kimi 时，会话索引
    ├── final.txt
    ├── metadata.json
    ├── proxy.log                       # 仅 API Key 模式
    └── <instance-id>.eval.json       # 评测完成后生成
```

Codex 推理不再使用 `--ephemeral`。运行器从 `<instance-id>.codex.jsonl` 读取当前 `thread.started` ID，只复制与该 ID 对应的原生 rollout 到 `codex-sessions/`，不会把 ChatGPT 登录 volume 中的历史会话一起复制。把该目录按原层级还原到 `$CODEX_HOME/sessions/` 后，可以使用 `codex exec resume <session-id>` 恢复；具体 ID 记录在 `codex-session.json`。`history.persistence=none` 仍然保留，因为它只关闭额外的 `history.jsonl`，不影响原生 rollout。

Kimi 的 `sessions/` 和 `session_index.jsonl` 现在都按必需产物复制，并检查至少包含 `state.json` 与可重放的 `wire.jsonl`。Codex 或 Kimi 的原生 session 缺失、无效或复制失败时，实例分别标记为 `codex_artifact_failed` 或 `kimi_artifact_failed`，但已经生成的 submission 仍会打包保留。

DSH 运行时会跟踪容器内持续追加的主会话 JSONL，并实时显示 turn、step、模型请求、工具调用结果和 Token 用量；消息正文、工具参数及工具输出不会打印到终端。运行结束后，顶层 `<instance-id>.dsh.jsonl` 会用持久化主会话的完整内容校准，全部主/子会话仍保存在 `dsh-sessions/`。如果 DSH 没有生成未压缩 session 或完整目录复制失败，该实例会记录为 `dsh_artifact_failed`，但已经生成的 submission 仍会打包保留。

最终分数以 `programbench info` 的输出为准；官方评测成功完成后，`./pb eval` 会自动调用该命令。

## 把 Codex rollout 转成 Markdown

仓库提供了一个不依赖第三方包的解析脚本，可以把 `codex exec --json` 生成的 `.codex.jsonl` 转成便于阅读的 Markdown 时间线：

```bash
python3 scripts/codex_jsonl_to_markdown.py \
  runs/<run-name>/<instance-id>/<instance-id>.codex.jsonl
```

默认在输入文件旁生成 `<instance-id>.rollout.md`。输出会保留 agent message，并将每条消息之后、下一条消息之前的工具调用按类型聚合，列出调用次数、失败数和未完成数；末尾还会汇总 Token 用量及错误。

需要查看每次工具调用的简短摘要时添加 `--details`；输出到标准输出时使用 `-o -`：

```bash
python3 scripts/codex_jsonl_to_markdown.py \
  runs/<run-name>/<instance-id>/<instance-id>.codex.jsonl \
  --details \
  -o -
```

可选参数 `--include-reasoning` 会加入 Codex 提供的 reasoning summary，`--strict` 会在遇到损坏的 JSONL 行时立即失败。默认模式会跳过损坏行，并在 Markdown 末尾记录解析警告。

## 可复现性与隔离措施

- 默认固定使用 ProgramBench `1.2.4`、Codex CLI `0.147.0`、DeepSeek Harness `0.1.0-rc.6` 和 Kimi Code `0.36.0`。
- 推理使用官方 `task_cleanroom_v6` 镜像，并以移除了 `SYS_PTRACE` 权限的无特权 `agent` 用户运行。
- API Key 模式下，每个任务都有独立的 Docker `--internal` 网络。唯一同时连接内外网络的是一个只读代理：Codex 运行时仅接受 Responses 路径，DSH/Kimi 运行时仅接受 Chat Completions 路径，并且只会把请求转发到一个固定的上游 URL。
- ChatGPT 登录模式下，登录目录通过独立 Docker volume 挂载，以便 Codex 正常刷新令牌。Codex 权限 profile 让 workspace 保持可写，但拒绝模型命令读取整个登录目录并禁止这些命令联网；项目被标记为不受信任，以跳过项目级 `.codex` 配置和 hook；同时不再使用跳过沙箱的危险参数。
- Codex 的 Linux 权限 profile 依赖 bubblewrap。为让内层 bubblewrap 在 Docker 中工作，ChatGPT 任务容器使用固定版本的 setuid bubblewrap、显式加入 `SYS_ADMIN`、`SYS_CHROOT`、`SETUID`、`SETGID`，并放开外层 seccomp/AppArmor。任务接入公网桥接网络之前，运行器会真实执行两项内层沙箱探针：确认 `auth.json` 不可读，并确认 workspace 写入能够落盘。任一探针失败就终止该实例，不会发起模型请求。API Key 模式不需要这些额外权限。
- Codex 网页搜索和子代理功能均被禁用；用户配置及规则不会加载；stdout JSONL 与当前会话的原生可恢复 rollout 都会保存，ChatGPT 登录 volume 中的其他历史会话不会复制到 run。
- DSH 使用官方 headless profile 和原生工具模式，关闭网页搜索、遥测和标题模型调用；会话以可直接读取的 JSONL 保存，元数据汇总主代理和子代理的 token 用量。
- Kimi 使用官方 print mode 和 `stream-json`，配置目录、用户 HOME 与技能目录均为每任务隔离；禁用遥测、自动升级、网页工具和 MCP 工具。`rg` 已固定在资产镜像中，不会尝试从无公网的任务容器下载；Token 汇总覆盖主代理和子代理的 `wire.jsonl`。
- `submission.tar.gz` 由任务容器内的 `agent` 用户创建，并排除参考程序 `./executable`、`.git` 和 Codex 状态文件。

API Key 模式仅在调试时使用 `--keep-containers`。该选项会保留代理容器，而代理容器的环境变量中包含所选上游服务的凭证；调试结束后请及时删除它。ChatGPT 登录模式会直接拒绝该选项。

官方参考资料：

- [ProgramBench 使用指南](https://github.com/facebookresearch/ProgramBench/blob/main/docs/README.md)
- [DeepSeek Harness CLI 与无头模式](https://github.com/deepseek-ai/deepseek-harness/blob/master/apps/cli/README.md)
- [DeepSeek Harness 命令行参考](https://github.com/deepseek-ai/deepseek-harness/blob/master/apps/cli/reference/README.md)
- [DeepSeek 官方 LLM adapter](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/llm/llm-deepseek/README.md)
- [Kimi Code CLI 无头模式](https://moonshotai.github.io/kimi-code/en/reference/kimi-command.html)
- [Kimi Code 配置文件](https://moonshotai.github.io/kimi-code/en/configuration/config-files.html)
- [Kimi Code 会话与轨迹](https://moonshotai.github.io/kimi-code/en/guides/sessions.html)
- [Codex 非交互模式](https://learn.chatgpt.com/docs/non-interactive-mode)
- [Codex CLI 命令与 session resume](https://learn.chatgpt.com/docs/developer-commands?surface=cli)
- [Codex 身份验证](https://learn.chatgpt.com/docs/auth)
- [Codex 无界面环境登录](https://learn.chatgpt.com/docs/auth#login-on-headless-devices)
- [Codex 权限 profile](https://learn.chatgpt.com/docs/permissions)
- [Codex 官方容器内 bubblewrap 配置](https://github.com/openai/codex/blob/main/.devcontainer/README.md)
- [Codex 自定义模型提供方](https://learn.chatgpt.com/docs/config-file/config-advanced#custom-model-providers)
- [GPT-5.6 Luna 模型说明](https://developers.openai.com/api/docs/models/gpt-5.6-luna)
