# DeepSeek Harness（dsh）调用途径调研

调研日期：2026-09-29（以官方仓库当前公开内容为准）。对象是 DeepSeek Harness agent harness，本报告不把 DeepSeek 模型 HTTP API 当作 Harness 调用接口。

## 结论

1. **当前最直接、官方支持的无 Python 调用方式是启动 dsh runtime，使用 stdio 上的 newline-delimited JSON-RPC。** 官方 Python SDK README 明确写明 SDK 驱动的是该协议，并且运行时由匹配版本的 `deepseek-harness-runtime-bin` 提供；协议请求至少包括 `initialize`、`session/prompt`、`shutdown`，通知包括会话事件/状态等。[Python SDK README](https://github.com/deepseek-ai/deepseek-harness/blob/master/python/sdk/README.md#deepseek-harness-python-sdk) [SDK protocol README](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/sdk/protocol/README.md)
2. **Go 可以直接实现这个 stdio JSON-RPC 客户端，绕过 Python SDK。** 需要自行实现 JSON-RPC line framing、初始化参数、prompt 结果/通知、错误、超时和进程生命周期；官方协议包是 TypeScript 库，不是 Go module。协议仍属 developer preview，官方明确警告会有兼容性破坏，不能把 wire schema 视为长期稳定 ABI。[官方主仓库 README](https://github.com/deepseek-ai/deepseek-harness#developer-preview) [协议包说明](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/sdk/protocol/README.md)
3. **更适合新 Go 重构的官方自动化入口是 ACP profile：标准 ACP v1 over JSON-RPC stdio。** 官方 `@deepseek-ai/dsh-acp` 定义了 `initialize`、session 新建/列表/恢复/关闭、prompt、取消、语义更新和 MCP 接入，支持一条连接并发多个 session；这比 dsh 私有 SDK JSON-RPC 更适合跨语言实现。但 ACP 只给标准语义更新，不给 DSH 专属展示数据、原始 provider delta 或完整工具 UI；若 Octagon 需要现有 `events.jsonl` 的原始事件，仍应使用 SDK 私有协议或读取 session JSONL。[ACP package README](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/acp/acp/README.md) [ACP group README](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/acp/README.md)
4. **官方没有发现 Go SDK。** 官方仓库明确列出 Python SDK 和 TypeScript/Node 的 `@deepseek-ai/dsh-sdk-protocol`、`@deepseek-ai/dsh-sdk-jsonrpc-server`；协议库只提供 TS 类型/传输实现。搜索官方仓库未发现 Go module 或 Go client。可行路线是 Go 自写客户端，或 Go 启动受限的 Python SDK sidecar。
5. **官方没有把 headless CLI JSONL 宣称为稳定 SDK 接口。** 当前架构文档列出 `headless`、`sdk`、`sdk-minimal`、`acp` 等 profile；Python SDK README 将 SDK profile 作为程序化入口。旧代码中使用的 `dsh --profile headless`/测试 driver 不应假设其输出与 SDK/ACP 等价；需针对当前 runtime 版本实测并锁定版本。

## 官方入口与协议能力

### A. Python SDK（现项目锁定 `0.1.0rc6`）

本地项目 `pyproject.toml` 锁定 `deepseek-harness-sdk==0.1.0rc6`，`docker/agent-runtime/versions.env` 同样锁定 runtime-bin `0.1.0rc6`。本地 adapter 依赖 `DeepSeekHarness`/`Session.run()`，并按通知流落盘事件。该版本属于本地历史基线，不能证明为官方当前最新版本；官方仓库当前文档使用未锁版本的 `pip install deepseek-harness-sdk`，且仍注明 SDK 与 runtime 必须匹配。

官方当前 SDK 文档确认：

- Python SDK 启动匹配的 `dsh --profile sdk`（或 `sdk-minimal`）子进程，要求显式 `DSH_HOME`/`dsh_home`，不会偷偷读取 `~/.dsh`。
- 可传 `provider`、`model`、`reasoning_effort`、`max_tokens`；`request_timeout_seconds` 控制请求等待，`close()` 结束 runtime。
- `Session.run()` 返回 `RunResult(session_id, final_response, finish_reason, events, notifications)`；`events` 是 root session，`notifications` 可包含已知 descendants。
- 官方说明 profile 仍需保留 SDK JSON-RPC server row；这说明协议是 runtime 与客户端之间的程序接口，而不是把 dsh 当作普通模型 HTTP API。

来源：[官方 SDK README（启动/生命周期/结果）](https://github.com/deepseek-ai/deepseek-harness/blob/master/python/sdk/README.md#start-a-runtime) [官方 Python SDK guide](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/user/guide/python-sdk.md#use-the-sdk-in-your-program) [官方 runtime/架构说明](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/architecture.md#application-launch)

### B. 私有 SDK JSON-RPC（Go 可复刻）

官方 `packages/sdk/protocol` 描述的是 JSON-RPC 2.0 over newline-delimited byte streams；官方 server 源码明确 server 通过 `@deepseek-ai/dsh-sdk-protocol` 接 stdin/stdout，并提供 `initialize`、`session/prompt`、`shutdown` 等方法。Go 端不需要 Python，只需启动同版本 `dsh --profile sdk`/`sdk-minimal` runtime，并实现协议。

来源：[官方协议库 README](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/sdk/protocol/README.md) [官方 JSON-RPC server 源码](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/sdk/server/src/index.ts) [官方 SDK README 的 method/result 描述](https://github.com/deepseek-ai/deepseek-harness/blob/master/python/sdk/README.md#results-and-notifications)

**限制：** 官方仓库把项目标为 developer preview，并警告会有 breaking changes；Go 实现必须锁定 runtime 镜像版本、记录协议快照，并在升级时跑兼容性测试。私有 SDK 协议的 `close`/进程终止语义也不能等同于 agent 优雅取消；应在 Go adapter 中设置 context deadline，超时先发可用的取消/关闭请求，最后杀掉 runtime 子进程并保留已收到的事件。

### C. ACP profile（推荐优先验证）

官方 ACP 包是面向自动化程序的 stdio JSON-RPC server。官方契约列出：

- ACP v1 初始化与能力协商；
- `session/new`、`session/list`、`session/resume`、`session/close`；
- 每 session 一次 in-flight prompt、语义更新、取消；
- 同一连接多个独立 session；
- 标准 stdio/HTTP MCP 声明；
- session 持久化，可跨进程 list/resume/close。

ACP 只输出标准语义更新（已提交的 assistant 文本、thought、通用工具生命周期等），明确不输出 DSH 专属 presentation、raw provider delta、完整 UI 工具流。若重构的验收只需要最终文本/状态/取消/session 恢复，Go 直接实现 ACP 客户端会比复刻私有 SDK 协议更稳妥；若必须保持本项目当前 dsh 原始事件格式，则 ACP 不足以替代现有 adapter，需要私有 SDK JSON-RPC 或由 Python sidecar 采集并转换。

来源：[官方 ACP README](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/acp/acp/README.md) [官方 ACP bundle/application README](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/bundle/acp-app/README.md) [官方 ACP automation note](https://github.com/deepseek-ai/deepseek-harness/blob/master/.agents/notes/implemented/simplification/2026-07-23-acp-automation-only-protocol.md)

### D. HTTP/Web/Headless

官方主 README 的公开运行示例是 `npx @deepseek-ai/dsh web`，默认提供 Web UI；架构文档将 `web`、`headless`、`sdk`、`sdk-minimal`、`acp` 作为 named profiles，并强调应用通过 `dsh --profile <name>` 启动。当前官方程序化文档没有把 Web UI 的 HTTP 接口当作稳定 agent automation API，也没有把 headless stdout 当作 Go SDK。故 HTTP 适合作为未来自行封装的服务边界，不应作为本次重构依赖的官方稳定协议。

来源：[官方主 README](https://github.com/deepseek-ai/deepseek-harness#run) [官方架构文档](https://github.com/deepseek-ai/deepseek-harness#application-launch) [官方 CLI reference](https://github.com/deepseek-ai/deepseek-harness/blob/master/apps/cli/reference/README.md)

## 对 Go 重构的建议

### 推荐决策

- **第一选择：先做 ACP adapter spike。** 让 Go 通过 `dsh --profile acp` 的 stdio JSON-RPC 完成 session/new → prompt → semantic updates → cancel/close，并验证现有任务的最终响应、工具动作可观测性、session 持久化和取消语义。
- **兼容优先时：实现私有 SDK JSON-RPC adapter。** 直接启动同版本 runtime，复刻官方 `packages/sdk/protocol` 的 line transport 和 request/notification 类型；以 `events.jsonl` fixture 对齐当前 Python adapter 的事件格式。该方案能最大限度保持现有评分语义，但要承担 preview 协议变更维护成本。
- **保底：Go 调度 + Python sidecar。** dsh SDK 版本与 runtime 由 sidecar 精确锁定，Go 只通过本项目自有受限 IPC（建议 Unix socket/JSON-RPC）收发标准化事件；将 Python 进程设置独立内存/CPU/PID 限额，超时直接杀 sidecar。该方案最少协议逆向工作，适合第一阶段上线。

### 必做验证

1. 运行时版本与协议版本一致；启动时做 `initialize` 能力/版本检查。
2. 事件必须流式写入，不能等整轮结果后一次性积累；Go 客户端设置 scanner/read buffer 上限与单行大小上限。
3. 覆盖 prompt 成功、模型错误、runtime 崩溃、EOF、超时、取消竞态、session resume、子 agent/descendant 事件和工具错误。
4. 明确 ACP 与私有 SDK 的数据差异：ACP 不保证现有 `events.jsonl` 的 raw event；若切 ACP，须更新兼容转换器和评分验收。
5. 把 developer preview 风险写入任务：固定 runtime 镜像/包版本、保留协议快照、升级必须跑 golden fixtures；不要依赖“最新”未锁版本。

## 未能证实的内容与限制

- 官方仓库当前没有公开 Go SDK；不能据此保证未来不会发布。
- 官方文档没有承诺 `headless` stdout JSONL 是稳定公共协议；不要把旧版测试 driver 的输出当作支持的接口。
- 官方公开页面展示的是仓库主分支当前文档；本地 `0.1.0rc6` 的行为仍需用锁定 runtime 做实测，尤其是取消、事件字段和 profile 组合。
- ACP 是标准化自动化面，但故意隐藏 DSH 原始事件/UI 数据；是否能满足 Octagon 评分必须通过 golden task 对比确认。
