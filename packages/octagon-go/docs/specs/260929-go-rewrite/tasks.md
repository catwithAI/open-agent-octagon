# OpenAgentOctagon Go 重构任务拆解

- 对应设计：[design.md](./design.md)
- 版本：v0.1
- 日期：2026-09-29
- 约定：任务完成必须满足“实现 + 自动化验证 + 文档/指标”；`P0` 为阻塞项，`P1` 为主路径，`P2` 为可后置项。
- 本次范围：只做代码重构、兼容层、自动化测试和本地可验证的资源治理；线上启停、生产切换、SQLite/data 迁移和人工运维由用户另行执行，不作为本任务验收项。

## 0. 任务规则与完成定义

- 每个任务只拥有一个明确交付物和责任边界。
- 不允许 Go/Python 两个调度器同时领取同一真实 attempt；影子运行使用隔离任务或只读数据库。
- 涉及状态、队列、资源限制的任务必须包含崩溃恢复和重复调用测试。
- 涉及事件、日志、trace、thinking、artifact 的任务必须验证上限、截断标记、脱敏和磁盘配额。
- 所有阶段出口条件通过后才允许进入下一阶段；未通过时保留当前线上实现并记录阻塞原因。

## 1. Phase 0：线上止血与基线

### T0-01 [P1] 提供服务资源配置模板（代码侧）

**依赖**：无

**工作**：提供 API、执行 worker、评分 worker 的 Docker Compose/systemd 配置模板、默认资源参数和启动自检代码；不执行线上部署、不负责人工启停。

**验收**：模板通过静态校验；启动自检能识别受控/未受控 cgroup 并给出明确状态；资源参数有单元测试。线上安装和启停不在本次范围。

### T0-02 [P0] 建立服务内存与 OOM 观测接口

**依赖**：T0-01

**工作**：在代码中记录 API/worker RSS、子进程 RSS、线程/FD、队列深度、事件/产物 bytes、cgroup `memory.events`、重启与 retry 次数；提供本地可验证的指标和告警规则。

**验收**：单测和集成测试能按 run/attempt 定位内存峰值和子进程；阈值告警和 OOM 事件解析有测试。线上采集和告警接入不在本次范围。

### T0-03 [P0] 导出兼容基线

**依赖**：无

**工作**：导出当前 OpenAPI、SQLite schema、路由错误响应、SSE/WebSocket 事件样例、典型任务 golden corpus，并存入 Go 仓库。

**验收**：CI 能从干净环境生成并比较 baseline；覆盖 healthz、run、attempt、events、scores、artifacts、rejudge、Stop。

### T0-04 [P0] 复现 OOM 与容量基准

**依赖**：T0-02、T0-03

**工作**：准备 1 MiB/100 MiB/1 GiB JSONL、大 thinking、长工具参数、巨大 stdout、并发 2/8/16/32 的压测场景；记录 Python 基线。

**验收**：得到内存—并发—吞吐曲线；区分 API、执行、评分、浏览器和 Docker 的内存；确认哪些场景会触发 OOM 或队列堆积。

### T0-05 [P1] Python 大文件读取止血

**依赖**：T0-04

**工作**：将 evaluator、conversation、analysis、security 等路径从全量 `list` 改为迭代/分页；为 API 查询增加 limit 上限；stdout/stderr 改为文件流和尾部摘要。

**验收**：1 GiB 输入处理时 RSS 不随文件大小线性增长；旧评分 golden corpus 结果一致；超限返回 infrastructure error 或带 `truncated` 标记。

## 2. Phase 1：Go 基础壳与只读路径

### T1-01 [P0] 初始化 Go 工程骨架

**依赖**：T0-03

**工作**：建立 Go module、cmd/internal 目录、配置加载、结构化日志、healthz、版本信息、优雅退出。

**验收**：`go test ./...`、静态检查和最小容器镜像通过；服务可读取同一配置并启动/停止。

### T1-02 [P0] SQLite repository 与迁移

**依赖**：T0-03、T1-01

**工作**：实现连接池、WAL、busy timeout、短事务和现有 schema 版本检查；封装 tasks/runs/attempts/scores/scoring_jobs 读写。本次只兼容现有 schema，不执行 schema migration 或数据搬迁。

**验收**：现有数据库可读写；并发读写无连接泄漏；schema 不匹配时给出明确错误；busy/锁超时映射为可重试错误。迁移脚本和数据搬迁不在本次范围。

### T1-03 [P0] 事件 segment writer/reader

**依赖**：T1-01

**工作**：实现按大小/行数封存的 JSONL segment、manifest、hash、尾部半行恢复、旧单文件兼容 reader。

**验收**：异常退出不损坏已封存段；1 GiB 测试以常数级内存读取；记录数、字节数、范围和 hash 可校验。

### T1-04 [P0] bounded admission 与 ResourceBudget

**依赖**：T1-01

**工作**：实现全局/按 agent/按 worker 类型的信号量、队列上限、单 attempt 预算、容量拒绝错误和资源摘要。

**验收**：队列满返回 429；没有无主 goroutine；取消会释放槽位；预算超限会停止领取或终止对应作业。

### T1-05 [P0] Go 只读 API

**依赖**：T1-02、T1-03

**工作**：实现现有只读 API：env/task/run/attempt/score、events/thinking/trace 分页、artifact manifest、healthz；保留旧错误字段。

**验收**：contract tests 与 FastAPI baseline 一致；默认 limit 和最大 limit 生效；大响应不会一次性拼入内存。

### T1-07 [P1] 现有 React 前端必要适配

**依赖**：T1-05

**工作**：复用现有 React 前端，只适配核心 API 的分页响应、资源超限/容量不足错误和延期功能状态；隐藏本次未迁移的非核心功能入口，不重新设计界面。

**验收**：事件、thinking、trace 等大数据视图按页加载；收到 `capacity_exhausted` 或预算超限时显示可理解的状态；延期功能不显示不可用入口；现有核心页面通过前端构建和接口回归测试。

### T1-06 [P1] Go API 灰度与回滚开关

**依赖**：T1-05

**工作**：增加按请求/租户/比例切流配置、Python fallback、版本标识和请求关联 ID。

**验收**：可在不重启前提下切换读流量；错误率、延迟、RSS 超阈值时能回滚；两个调度器不会同时领取作业。

## 3. Phase 2：durable queue 与评分 worker

### T2-01 [P0] Job lease、fencing token 与 reaper

**依赖**：T1-02、T1-04

**工作**：实现 queued/running/retry_wait/finished 状态、lease 续租、过期回收、递增 fencing token 和最大重试/退避。

**验收**：杀死 worker 后 job 可恢复；过期 worker 不能提交；重复领取不会重复 commit；执行重试和评分重试分开。

### T2-02 [P0] Python 场景/评分 sidecar 协议

**依赖**：T0-03、T1-03、T2-01

**工作**：保留现有 env 的 Python `core.py`/`scorer.py` 契约；定义 JSON-RPC/Unix socket 协议、manifest/file reference、schema version、超时、退出码和受限环境。Go 评分 worker 负责队列、预算和结果提交，sidecar 负责调用 Python 场景逻辑。支持旧 scorer 签名。

**验收**：现有 example 以及 `envs_path` 下当前所有正式 env 的 Python 契约可被 sidecar 调用；sidecar 崩溃、超时、内存超限均映射为 infrastructure failure；不在 Go/sidecar 间复制完整事件数组；凭据不进日志。

### T2-03 [P0] Score worker 与幂等提交

**依赖**：T2-01、T2-02

**工作**：实现评分领取、流式输入、并发上限、score/snapshot/manifest 写入及失败恢复。

**验收**：固定 corpus 分数与 Python 一致；重复 job 只产生一个当前投影；重启后 queued/running 可恢复；评分 RSS 受预算约束。

### T2-04 [P1] 评分结果和 rejudge 兼容

**依赖**：T2-03

**工作**：兼容当前 rejudge、rubric version、judge history、outbox/revision 语义。

**验收**：rejudge 失败保留上一次成功结果；历史记录 append-only；旧 API 响应不变。

### T2-05 [P1] 评分 worker 灰度

**依赖**：T2-03、T1-06

**工作**：在隔离环境做可选的 Python/Go score 比对；当前生产主路径按 owner 顺序切换，不要求同机双跑。

**验收**：顺序切换时不产生重复外部 judge 成本；若启用独立云服务器比对，输入 hash、状态、分数、证据计数差异可追踪。

## 4. Phase 3：execution worker 与 CLI adapter

### T3-01 [P0] 通用 Adapter/EventSink 接口

**依赖**：T1-03、T1-04

**工作**：实现 Adapter、AttemptInput、Result、Capabilities、EventSink、取消和错误分类。

**验收**：事件只经 bounded sink 写入；adapter 异常、取消、超时、基础设施失败分类稳定。

### T3-02 [P0] 子进程组和资源控制

**依赖**：T1-04、T3-01

**工作**：统一 `exec.CommandContext`、进程组、SIGTERM→宽限→SIGKILL、stdout/stderr 流式读取、cgroup/Docker 预算和孤儿进程清理。

**验收**：Stop/timeout 后无残留进程；大输出不撑爆内存；子进程峰值 RSS 有记录；worker 重启不遗留 lease。

### T3-03 [P1] claude-code/codex adapter

**依赖**：T3-02

**工作**：迁移 stream-json/CLI 解析、thinking/usage/tool-call 归一化、MCP 配置和 wire injection。

**验收**：典型任务 golden 事件、token usage、最终状态与 Python 对齐；凭据、命令和 header 脱敏。

### T3-04 [P1] opencode/kimi/mimo adapter

**依赖**：T3-03

**工作**：复用公共执行框架迁移剩余 CLI adapter。

**验收**：每个 adapter 均通过 capabilities、取消、预算、失败分类和产物回收测试。

### T3-05 [P1] blade-agent/dsh bridge

**依赖**：T3-01、T3-02

**工作**：blade-agent 通过 HTTP/Socket.IO bridge 接入；dsh 优先调研并实现官方 `dsh --profile sdk` 的 stdio newline-delimited JSON-RPC 直连（Go 自己实现协议 client），保留 Python SDK 作为兼容 fallback。两者都必须保持 session、artifact 和 trace 语义。

**验收**：blade bridge 崩溃可恢复；dsh JSON-RPC 的 initialize/session/turn、notification、超时、close、stderr tail 和错误码有 golden tests；不在 Go 内缓存完整流；外部 session/成本不会重复结算。

### T3-07 [P0] 产物回收与 manifest 兼容

**依赖**：T3-01、T3-02、T3-06

**工作**：保持现有 workspace/artifact 目录结构、manifest/hash、回收优先级、文件数量/深度边界和 infrastructure 失败标记；Go 内部使用流式扫描和配额控制。

**验收**：固定任务的产物树、manifest/hash、回收失败状态与 Python 结果一致；大目录扫描不把全部文件内容载入内存；回收失败不会伪装成 agent 低分。

### T3-06 [P0] Execution worker durable dispatch

**依赖**：T2-01、T3-02

**工作**：将 run/attempt dispatch 接入 durable queue、lease、admission、artifact 目录和状态机。

**验收**：服务重启可恢复；cancel/timeout 与 DB 状态一致；真实 agent 不会被 Python/Go 双重执行。

## 5. Phase 4：wire、分析与生产切换

### T3-08 [P0] 安全隔离与判定兼容

**依赖**：T3-01、T3-02、T3-06

**工作**：保持 workspace/path 隔离、凭据脱敏、命令和工具调用扫描、审批/拒绝、security metadata 和安全反应字段；Go 采用流式扫描，sidecar/agent 进程沿用独立环境和最小权限。

**验收**：安全 golden corpus 的命中级别、拦截动作和记录字段与 Python 一致；凭据不进日志、事件或诊断包；安全证据缺失时明确标记 coverage gap，不得当作“安全通过”。

### T3-09 [P0] 成本、token usage 与凭据隔离兼容

**依赖**：T3-01、T3-02、T3-06

**工作**：保持 token usage、模型价格、成本估算/结算、审计字段和失败语义；凭据只通过受限环境变量或进程内 secret handle 传递，生命周期绑定 run/attempt，结束后清理。

**验收**：固定 adapter/scorer corpus 的 usage、成本和审计结果与 Python 一致；凭据不会写入 SQLite、日志、events、wire、artifact 或诊断包；重复提交不会重复结算。

### T4-01 [P1] wire collector 独立化

**依赖**：T1-03、T3-01

**工作**：迁移 HTTP/MCP/SSE collector、脱敏、manifest、fail-open/strict 策略；采集落盘与执行解耦。

**验收**：保持现有 wire 记录、脱敏、manifest 和恢复语义；wire 失败不阻断 agent，但必须记录 capability gap；payload 有上限；恢复后 manifest 可重建；不得静默丢失 wire 证据。

### T4-02 [P2] analysis/insights/rubric 等低频功能清单（后续，不纳入本次交付）

**依赖**：T2-03、T3-06

**工作**：只盘点 research、iteration、cost ledger、provenance、normalization、insights、rubric evolution 的接口、数据依赖和后续拆分边界；本次不迁移、不接入 Python sidecar。

**验收**：形成后续任务清单和兼容边界；这些功能明确标记为延期，不作为本次 Go 重构完成条件。

### T4-03 [P0] 全链路可观测性与告警

**依赖**：T0-02、T1-04、T2-03、T3-06

**工作**：接入 Prometheus、pprof 限制访问、资源阈值告警、OOM 诊断包、run/attempt 关联日志。

**验收**：能区分 Go heap、子进程、浏览器、容器和页缓存；凭据/业务正文不会进入诊断包；高水位触发暂停领取。

### T4-04 [P0] 端到端容量与故障压测

**依赖**：T2-03、T3-06、T4-01、T4-03

**工作**：运行 2/8/16/32 并发、超大事件、磁盘满、SQLite busy、sidecar 崩溃、agent 卡死、SIGTERM 无响应、cgroup OOM 场景。

**验收**：完成不同并发和输入规模下的前后对比，记录控制进程、sidecar、agent 子进程和容器的资源曲线；结果用于优化和容量规划，不设置固定性能门槛。超预算时应拒绝/终止对应作业且 API 保持可用；重启恢复率 100%。

### T4-05 [P1] 切换/回滚接口与本地演练

**依赖**：T1-06、T2-05、T4-04

**工作**：实现停止领取、排空 lease、owner 标记、回滚状态和旧 worker 兼容接口；用本地容器/测试数据库演练，不执行线上切换和人工启停。

**验收**：本地故障测试中无重复提交，停止领取和回滚状态可验证；连续 7 天线上稳定性观察、生产切换和人工回滚不在本次范围。

## 6. 跨阶段质量门禁

- `go test ./...`、静态检查、竞态检测、fuzz、SQLite 集成测试必须通过。
- API contract、状态机、幂等、重启恢复、资源限制、脱敏和路径安全均有自动化测试。
- 每次基准测试记录 commit、配置、机器规格、并发、输入规模、RSS P50/P95/P99、吞吐、延迟和失败率；指标用于比较和定位回归，不作为固定性能验收门槛。
- 每个阶段出口生成差异报告：状态、分数、事件数、token usage、artifact hash、成本和资源峰值。
- 最终验收必须覆盖当前 `envs_path` 下所有正式 env；新增 env 继续遵守现有 Python core/scorer 契约即可接入。
- 所有线上切换必须有明确 owner、停止条件、回滚命令和观测面板。

## 7. 依赖图摘要

```text
T0-01 → T0-02 → T0-04 → T0-05
T0-03 ────────────────┬→ T1-01 → T1-02 → T1-05 → T1-07 → T1-06
                      ├→ T1-03 ────────────┐
                      └→ T2-02 → T2-03 → T2-05
T1-04 ────────────────┘       │
T2-01 → T2-03 → T3-06 → T3-07 → T4-04 → T4-05
T3-01 → T3-02 → T3-03/04/05 → T3-07/08/09 ┘
T1-03 + T3-01 → T4-01
```

## 8. 已确认决策

- 生产部署采用 Docker Compose 拆分 `api`、`exec-worker`、`score-worker`；本次只提供代码和配置模板，不执行线上部署。
- 初始资源配置按 2 个执行槽、1 个评分槽设计；资源不足时暂停领取任务。
- Phase 1/2 继续兼容 SQLite WAL；本次不执行 schema migration 或 data 迁移。
- Python scorer 使用 Unix socket JSON-RPC sidecar；现有 `core.py`/`scorer.py` 契约保留。
- Go/Python 按顺序切换和取代；生产不做同机双跑。若未来需要并行验证，另开云服务器和隔离环境。
- 核心 API、现有 SQLite schema、事件格式、评分语义必须兼容；延期功能 API 返回明确不可用错误。
- 复用现有 React 前端，只做分页、资源错误和延期入口适配。
- 所有现有 agent adapter 都纳入本次交付；dsh 优先使用官方 `dsh --profile sdk` 的 stdio newline-delimited JSON-RPC，Python SDK 仅作 fallback。
- dsh 以原始事件和评分兼容为优先，ACP 仅作为后续候选。
- 当前 `envs_path` 下所有正式 env 都必须可执行和评分；新增 env 继续遵守 Python 契约即可接入。
- wire、产物回收、安全判定、成本/token usage/审计和凭据隔离均属于核心兼容范围。
- 不设置固定性能指标；只保留前后基准测试和资源观测，用于判断优化效果和定位回归。
- research、iteration、cost ledger、provenance、normalization、insights、rubric evolution 等非核心功能迁移延期。

## 9. 本次明确排除项

以下事项不属于本次代码重构交付：research、iteration、cost ledger、provenance、normalization、insights、rubric evolution 等非核心功能迁移；线上服务器启停、Docker/systemd 实际安装与变更、SQLite/data 目录备份与迁移、生产流量切换、线上 7 天观察、真实 agent 双跑和云服务器采购。任务只提供实现所需的代码、配置模板、迁移兼容接口、测试和运行说明。

## 10. dsh 调研结论（纳入 T3-05）

官方 DeepSeek Harness 当前提供 SDK profile：`dsh --profile sdk` 通过 stdio 承载 newline-delimited JSON-RPC；官方 Python SDK 是启动该 runtime 的 subprocess client，TypeScript SDK 共享同一 runtime/protocol。官方 protocol 文档也明确了请求/结果/通知类型、JSON-RPC 错误码和传输关闭行为。

因此 Go 不必把 dsh 永久绑定在 Python SDK 上：优先实现受限的 Go JSON-RPC client，启动 `dsh --profile sdk`，以 manifest/session 配置和文件引用传递工作区；Python SDK 仅在运行时版本不支持稳定 profile、插件组合不兼容或协议差异未解决时作为 fallback。实施前必须锁定 dsh runtime 版本、profile manifest、协议 schema 和启动参数，并用实际版本做兼容测试；官方项目仍在快速演进，不能把当前 master 自动视为生产稳定协议。官方 ACP profile 可作为后续标准化候选，但 ACP 不提供当前 Octagon 所需的完整 dsh 原始事件；本次以 SDK JSON-RPC 保持 events/thinking/tool-call/评分兼容，ACP 不替换主路径。

来源：

- [DeepSeek Harness SDK README](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/sdk/README.md)
- [DeepSeek Harness SDK protocol](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/sdk/protocol/README.md)
- [DeepSeek Harness Python SDK](https://github.com/deepseek-ai/deepseek-harness/blob/master/python/sdk/README.md)
- [DeepSeek Harness CLI reference](https://github.com/deepseek-ai/deepseek-harness/blob/master/apps/cli/reference/README.md)
- [DeepSeek Harness architecture / ACP profile](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/architecture.md)
