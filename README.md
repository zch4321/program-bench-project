# ProgramBench + Codex CLI 测试工具

本仓库使用 Codex CLI 构建一套可复现的 ProgramBench 推理测试框架。它会把每个任务的工作目录打包成 `submission.tar.gz`，并可调用 ProgramBench 官方评测器完成评分。

支持两条鉴权链路：

```text
API Key / Responses 适配器                  ChatGPT 订阅登录
           ↑                                      ↑
受限代理（只开放 Responses 路径）          Codex 原生 OpenAI 通道
           ↑                                      ↑
内部网络中的 cleanroom 任务       cleanroom 任务中的 Codex 父进程
                                                  │
                                  沙箱化命令：无公网、禁止读取登录目录
```

Codex 可以正常使用本地 shell 和文件编辑工具。对于每个测试实例，本工具都会保留 Codex 的 JSONL 事件流、标准错误输出、最终回复、Token 用量、运行元数据及提交压缩包；API Key 模式还会保留代理日志。

## 环境要求

- Linux x86_64/amd64 服务器。ProgramBench 官方镜像无法直接在 ARM、macOS 或 Windows 上运行。
- 已安装 Docker Engine 和 Compose v2 插件。
- ChatGPT 登录模式需要 Docker daemon 允许 `--cap-add` 以及 seccomp/AppArmor 安全选项；普通 rootful Docker 可用，受限的 rootless Docker 或托管容器环境可能无法启动内层 bubblewrap，运行前探针会明确失败。
- 宿主机可以访问互联网，以便拉取镜像、调用模型服务和下载评测数据。API Key 模式下任务容器只有内部网络；ChatGPT 登录模式下 Codex 父进程可以连接 OpenAI，但模型执行的 shell 命令仍被沙箱禁止联网。
- 通过 API 调用模型时不需要 GPU。

默认资源限制与已发布的基线环境一致：每个推理容器使用 20 个 CPU、60 GB 内存，最长运行 6 小时。你可以在 `.env` 中修改这些设置，也可以通过 `--cpus`、`--memory` 和 `--wall-time` 参数覆盖。每个并发 worker 都需要一份独立的资源配额。完整运行全部 200 个任务还需要大量磁盘空间，因此建议先从单个任务开始。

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

./pb eval sol-hyperfine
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

比较不同模型时，请确保所有模型使用完全相同的任务选择、提示词、Codex 版本、资源限制和推理设置。

## 模型配置

模型配置位于 `configs/models.yaml`。随附模板中定义了以下配置：

- `openai-login`
- `sol`
- `kimi-k3`
- `deepseek-v4-flash`
- `deepseek-v4-pro`

`openai-login` 使用 ChatGPT 登录态和 Codex 原生 OpenAI 提供方，不需要 `base_url` 或 `api_key_env`：

```yaml
profiles:
  openai-login:
    auth: chatgpt
    model: gpt-5.6-sol
    reasoning_effort: high
    reasoning_summary: none
```

如果你的 `configs/models.yaml` 是从旧版本保留下来的，请把上面的 `openai-login` 段手动加入该文件；不要为了加入它而覆盖已经填写好的 Kimi 或 DeepSeek 配置。

其余配置默认使用 `auth: api_key`。Codex 自定义模型提供方要求 OpenAI Responses 协议，因此 Kimi 和 DeepSeek 配置中的 URL 必须指向实现了 Responses 协议的端点或适配器，并支持流式响应及 Codex 工具调用条目。仅兼容 Chat Completions 的 URL 无法使用。

配置示例：

```yaml
profiles:
  my-model:
    model: provider-model-id
    base_url: https://responses-adapter.example/v1
    api_key_env: MY_MODEL_API_KEY
    reasoning_effort: high
    reasoning_summary: none
```

`reasoning_effort` 可设置为 `minimal`、`low`、`medium`、`high`、`xhigh` 或 `max`。具体等级是否生效取决于所选模型及 Responses 适配器是否支持；不填写时使用模型或适配器的默认值。

把 `MY_MODEL_API_KEY` 添加到 `.env`。运行器会读取该文件，但不会把它复制到任务镜像或输出目录中。

可选配置字段包括：

- `context_window`
- `supports_reasoning_summaries`
- `service_tier`
- `auth_header` 和 `auth_scheme`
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
    ├── final.txt
    ├── metadata.json
    ├── proxy.log                       # 仅 API Key 模式
    └── <instance-id>.eval.json       # 评测完成后生成
```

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

- 默认固定使用 ProgramBench `1.2.4` 和 Codex CLI `0.147.0`。
- 推理使用官方 `task_cleanroom_v6` 镜像，并以移除了 `SYS_PTRACE` 权限的无特权 `agent` 用户运行。
- API Key 模式下，每个任务都有独立的 Docker `--internal` 网络。唯一同时连接内外网络的是一个只读代理：它仅接受 `/responses` 和 `/responses/compact`，拒绝托管工具及网页工具，并且只会把请求转发到一个固定的上游 URL。
- ChatGPT 登录模式下，登录目录通过独立 Docker volume 挂载，以便 Codex 正常刷新令牌。Codex 权限 profile 让 workspace 保持可写，但拒绝模型命令读取整个登录目录并禁止这些命令联网；项目被标记为不受信任，以跳过项目级 `.codex` 配置和 hook；同时不再使用跳过沙箱的危险参数。
- Codex 的 Linux 权限 profile 依赖 bubblewrap。为让内层 bubblewrap 在 Docker 中工作，ChatGPT 任务容器使用固定版本的 setuid bubblewrap、显式加入 `SYS_ADMIN`、`SYS_CHROOT`、`SETUID`、`SETGID`，并放开外层 seccomp/AppArmor。任务接入公网桥接网络之前，运行器会真实执行两项内层沙箱探针：确认 `auth.json` 不可读，并确认 workspace 写入能够落盘。任一探针失败就终止该实例，不会发起模型请求。API Key 模式不需要这些额外权限。
- Codex 网页搜索和子代理功能均被禁用；用户配置及规则不会加载；会话为临时会话；完整 JSONL 运行轨迹会被保存。
- `submission.tar.gz` 由任务容器内的 `agent` 用户创建，并排除参考程序 `./executable`、`.git` 和 Codex 状态文件。

API Key 模式仅在调试时使用 `--keep-containers`。该选项会保留代理容器，而代理容器的环境变量中包含所选上游服务的凭证；调试结束后请及时删除它。ChatGPT 登录模式会直接拒绝该选项。

官方参考资料：

- [ProgramBench 使用指南](https://github.com/facebookresearch/ProgramBench/blob/main/docs/README.md)
- [Codex 非交互模式](https://learn.chatgpt.com/docs/non-interactive-mode)
- [Codex 身份验证](https://learn.chatgpt.com/docs/auth)
- [Codex 无界面环境登录](https://learn.chatgpt.com/docs/auth#login-on-headless-devices)
- [Codex 权限 profile](https://learn.chatgpt.com/docs/permissions)
- [Codex 官方容器内 bubblewrap 配置](https://github.com/openai/codex/blob/main/.devcontainer/README.md)
- [Codex 自定义模型提供方](https://learn.chatgpt.com/docs/config-file/config-advanced#custom-model-providers)
