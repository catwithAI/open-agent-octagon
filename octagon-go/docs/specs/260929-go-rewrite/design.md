# OpenAgentOctagon Go 重构方案

- **版本**：v0.1
- **日期**：2026-09-29
- **范围**：将当前 Python/FastAPI 后端逐步重构为 Go 服务，保持前端与评测场景契约兼容，并通过隔离、背压和资源预算解决 OOM 崩溃。
- **目标目录**：`/Users/thoma/self_codes/open-agent-octagon-go`

## 1. 背景与诊断结论

OpenAgentOctagon 是同任务多 agent 对比评测框架。后端同时承担 HTTP API、run/attempt 调度、CLI/SDK 适配器、事件与思考过程采集、wire 观测、产物回收、评分、分析和 SQLite 持久化。当前 Python 服务由单个 uvicorn 进程承载大量异步任务，并启动 agent CLI、浏览器、Docker 沙盒等子进程。

### 1.1 线上证据

在 `bladeai@192.168.130.49` 上进行只读检查得到：

- 主机 14 GiB 内存、11 GiB swap；当前 Python uvicorn RSS 约 618 MiB、VmSize 约 2.8 GiB、45 个线程。
- 内核日志记录 **2026-09-28 10:08:47**：全局 OOM 杀死 `uvicorn`，`total-vm=25440128 kB`、`anon-rss=13458524 kB`（约 12.8 GiB）。这确认了当次事故属于宿主机全局 OOM，受害进程为 uvicorn。日志没有历史堆快照，尚不能确定触发接口、对象持有链，也不能仅凭这一条记录证明持续泄漏。
- **2026-09-24 16:24**：Docker cgroup 内多个 Python 进程各约 3.0 GiB RSS，连续触发 cgroup OOM；该容器的服务身份尚未核实，不能据此归因于 Octagon 或评分任务，暂列独立待查事件。
- 当前 uvicorn 的 cgroup 为 `user.slice/user-1000.slice/session-30709.scope`，不在专用 systemd/Docker 服务边界内；`docker-compose.yaml` 中虽有 `mem_limit: 6g`，但实际启动路径 `start.sh` 直接运行 uvicorn，Compose 上限未覆盖该路径；该 session 的祖先 cgroup 是否另有限额尚未核实。

### 1.2 代码侧主要风险

1. `backend/evaluator.py`、`conversation/summary.py`、分析和安全模块会把完整 `events.jsonl`、`thinking.jsonl`、`trace.jsonl` 读成内存 `list[dict]`；大任务的事件、工具参数和思考文本会同时存在多份。
2. `backend/runtime_state.py` 用进程级 map 保存 attempt task、run task、credential 和环境对象；任务取消、异常或客户端断开时若清理不完整，会形成长期引用。
3. 调度、评分、wire recovery、rubric evolution、sweeper 等后台协程在应用进程内并存；`asyncio.to_thread`/线程池和外部 agent 子进程叠加，峰值不可预测。
4. agent CLI、Chrome、Docker sandbox 与 API 服务共享宿主机资源；当前服务没有统一的进程级、attempt 级、子进程级内存预算和 admission control。
5. SQLite 读写、产物扫描、快照复制、JSON 解析和评分在同一服务生命周期内完成；部分操作是同步 I/O，可能阻塞事件循环，触发任务堆积和重试放大。
6. 观测数据缺少硬性大小限制、采样/截断策略和磁盘配额；错误时的日志、wire payload、stdout/stderr 可能无界增长。

结论：Go 可以降低单请求运行时开销并提供更清晰的并发控制，但**单纯把 Python 代码逐行翻译成 Go 不能解决 OOM**。重构必须同时完成边界隔离、流式处理、持久化队列和资源预算。

## 2. 目标与非目标

### 2.1 目标

- 在功能和 API 层兼容现有 Web 前端、评测 env、agent adapter 和历史数据。
- 服务进程常驻内存目标：空闲 P95 < 150 MiB；8 个并发 attempt、4 个评分 worker 时 P95 < 1 GiB（不含 agent/Chrome/Docker 子进程），峰值超过预算时拒绝或排队而非继续分配。
- 所有大对象采用流式读取、分块传输或对象文件引用；单个 JSON/事件/产物均有尺寸上限。
- 执行、评分、分析、wire 采集可独立重启；服务重启后可从 SQLite durable queue 恢复 queued/running 作业。
- 提供 Prometheus 指标、pprof、OOM 前告警和带 attempt/run 维度的结构化日志。
- 支持从 Python 版本灰度切换、双写比对和快速回滚。

### 2.2 非目标

- 第一阶段不重写 React 前端，不改变 env `core.py`/`scorer.py` 的 Python 合约。
- 第一阶段不把 agent CLI、Chrome、Docker sandbox 翻译成 Go；Go 通过受控子进程或 sidecar 调用它们。
- 不承诺 Go GC 能替代限流、cgroup 和数据生命周期治理。

## 3. 总体架构

采用模块化单体 + 独立 worker 的过渡架构，最终可拆为 4 个可独立部署进程：

```text
                  ┌──────────────┐
 Web / CLI ──────►│ Go API       │──────► SQLite（元数据/队列）
                  │ auth/CRUD    │
                  └──────┬───────┘
                         │ durable jobs
              ┌──────────┴──────────┐
              ▼                     ▼
       ┌──────────────┐      ┌──────────────┐
       │ Execution    │      │ Scoring      │
       │ Worker       │      │ Worker       │
       │ adapter/IPC  │      │ stream eval  │
       └──────┬───────┘      └──────┬───────┘
              │                     │
              └──────► Artifact/Object Store ◄──────┘
                         (文件 + hash + quota)

       Wire Collector / Env Gateway（独立 goroutine 或进程，流式落盘）
       Python Compatibility Runner（仅执行 env scorer/core 的受控 sidecar）
```

初始部署可以使用一个 Go binary 的 `api`、`worker-exec`、`worker-score` 子命令；生产部署建议拆成不同 systemd unit 或 Docker service，使 API 不会被 agent/评分的内存峰值拖垮。

### 3.1 进程边界

- `octagon-api`：只做鉴权、参数校验、SQLite 短事务、状态查询和 enqueue；禁止执行 agent、扫描大目录和加载完整轨迹。
- `octagon-exec`：从 durable queue 领取 attempt，按全局/agent/env 信号量运行 adapter；每个 attempt 使用独立 workspace、子进程组和资源预算。
- `octagon-score`：领取评分 job，流式消费输入文件；Python scorer 通过 sidecar RPC 调用，输入采用文件引用和受限 IPC，不在 Go 与 Python 间复制完整 payload。
- `octagon-wire`（可选）：独立采集 HTTP/MCP/SSE，写压缩 JSONL 或二进制 segment；采集失败不能阻断执行。

## 4. 资源治理设计（解决 OOM 的核心）

### 4.1 分层预算

配置示例：

```yaml
resources:
  service_memory_mb: 1024
  max_active_attempts: 8
  max_active_scoring_jobs: 4
  max_active_wire_captures: 8
  per_attempt_memory_mb: 768
  per_attempt_output_mb: 512
  per_attempt_events: 200000
  per_event_bytes: 262144
  max_log_line_bytes: 1048576
  max_workspace_bytes: 4096MiB
  queue_max_depth: 1000
```

- API 在 admission 时检查全局预算和队列深度；队列满时返回 429/`capacity_exhausted`；执行容量不足但队列有空间时持久化排队，不创建无主后台任务。
- worker 启动子进程时设置 process group、CPU/文件大小限制和 cgroup 内存上限（不默认用地址空间限制替代 RSS 限制，避免影响 Go/Node 的虚拟地址预留）；Docker 模式传递 `--memory`、`--pids-limit`、`--cpus`。
- 线上必须以 systemd `MemoryMax` 或 Docker `mem_limit` 运行，禁止 `start.sh` 直接把服务放到用户 session slice。
- OOM 或 worker 崩溃后由 lease/reaper 将 job 标记为 retryable，指数退避且有最大重试次数；不能无限重启造成 OOM 风暴。

### 4.2 流式事件管道

- 事件写入 append-only segment：`events/attempt_id/000001.jsonl.zst`，每个 segment 达到 8 MiB 或 10,000 行即封存；活跃段先写普通 JSONL，封存后压缩。索引保存段号与记录范围，崩溃时忽略尾部半行并恢复索引。
- 读取端只允许 iterator/分页 API；评分和安全扫描按行处理，统计值使用计数器、Reservoir Sampling 或外部排序，禁止 `read_text().splitlines()` 和全量 `json.loads` 列表。
- 单个事件按字节截断并记录 `truncated=true`；敏感字段先脱敏再落盘。
- API 的 trace/thinking 查询默认分页（limit 上限 500），导出使用异步 job + 下载文件，不在 HTTP 响应中拼完整数据。
- 大型 stdout/stderr 直接流入文件，内存只保留最后 N KiB 摘要。

### 4.3 生命周期与泄漏防护

- 长生命周期任务的 goroutine 绑定 `context.Context`，attempt 结束、超时或客户端 Stop 时 cancel，`errgroup` 等待子任务退出。
- 内存中的 map 只保留状态摘要和 job handle；完成/失败/取消统一 `defer` 清除 credential、task handle、临时目录引用。
- 使用 bounded channel；生产者满时阻塞或丢弃低优先级观测并计数，禁止无界队列。原始执行证据不得静默丢弃；达到上限时记录 coverage gap，必要时将评分标为证据不足，只有明确声明可丢弃的遥测允许采样。
- 每 30 秒执行 orphan reaper：检查数据库 lease、进程组、workspace 和 channel 状态；超过 TTL 的引用强制回收。

## 5. Go 技术栈与代码组织

- Go 使用实施时仍受支持的稳定版本（立项时锁定），HTTP 候选使用 `net/http` + `chi`，JSON 使用标准库；不引入反射型大框架。
- SQLite 驱动候选为 `modernc.org/sqlite`（纯 Go，便于单 binary）；启用 WAL、busy timeout、连接池上限和事务超时。若并发写入继续成为瓶颈，再迁移 PostgreSQL，保持 repository 接口不变。
- 配置：`envconfig`/标准 `flag` + YAML；启动时完成 schema/version 校验。
- 日志：`log/slog`；指标：Prometheus；诊断：`net/http/pprof` 仅绑定内网或 Unix socket。
- 子进程：`os/exec` + `SysProcAttr.Setpgid`，统一 stdout/stderr reader、超时、信号和退出原因。
- 测试：Go 单测、SQLite 集成测试、property/fuzz（事件解析、脱敏、状态机）、k6/vegeta 压测；Python compatibility sidecar 保留现有 pytest。

建议目录：

```text
cmd/octagon/{api,exec-worker,score-worker}/main.go
internal/{api,config,domain,repository,queue,admission,executor,scoring,artifacts,events,wire,observability,process}
compat/python-runner/
proto/                         # 如采用 gRPC；HTTP 可先保留
migrations/
docs/specs/
```

## 6. 领域模型与状态机

保留现有 `tasks/runs/attempts/scores/scoring_jobs` 的业务含义和 ID 格式。Go repository 负责读写同一 SQLite schema，新增字段采用 additive migration：

- `lease_owner`、`lease_expires_at`、`attempt_count`、`last_error_code`。
- `resource_budget_json`、`resource_peak_json`、`truncated_json`。
- `event_segments` 元数据表（attempt、segment、bytes、records、sha256、sealed_at）。

attempt 状态只允许以下单向路径：

```text
queued → running → execution_finished → scoring → completed
                 ├→ timeout/failed/cancelled
scoring → scoring_retry_wait → scoring
```

状态更新和 job lease 在同一 SQLite 事务内完成。API Stop 先写 cancellation intent，再由 worker 发送 SIGTERM→宽限期→SIGKILL，最后提交终态，避免“数据库已停但进程仍跑”。

## 7. Python 兼容层与迁移策略

### 7.1 env/scorer 兼容

第一阶段保留 `envs/<name>/core.py`、`scorer.py`：

- Go 只负责准备只读输入目录、env.db、JSONL 文件引用和环境变量。
- `python-runner` 是受限 sidecar，使用 JSON-RPC over stdin/stdout 或 Unix socket；消息包含 schema version、attempt_id、input manifest，而不是完整事件数组。
- sidecar 的 stdout/stderr 有上限，退出码、超时、内存超限映射为明确的 infrastructure failure。
- 后续可为高频 scorer 提供 Go SDK，按 env 逐个迁移，不要求一次替换全部场景。

### 7.2 adapter 兼容

将 adapter 抽象成：

```go
type Adapter interface {
    Name() string
    Run(ctx context.Context, in AttemptInput, sink EventSink) (Result, error)
    Capabilities() Capabilities
}
```

优先迁移无第三方 SDK、纯 CLI 的 `claude-code`/`codex`/`opencode`；blade-agent、dsh 先通过兼容 sidecar 或 HTTP/Socket.IO bridge 接入。所有 adapter 共用进程组管理、事件 sink、预算和 cancellation，避免当前各自实现产生不一致。

## 8. API 与数据兼容

- 以现有 `/api/healthz`、env/task 列表、run 创建、attempt 查询、Stop、rejudge、scores、events/thinking/trace、artifacts、wire 查询为兼容基线。
- OpenAPI 从现有 FastAPI 导出并冻结为 `docs/specs/260929-go-rewrite/openapi-baseline.json`；Go 版本 CI 做 contract test。
- 错误响应保留 `error_code`、`message`、`attempt_id` 等字段；新增容量错误不复用 agent failure。
- 旧数据目录只读兼容；事件读取器同时支持旧单文件和新 segment manifest。
- 前端无需感知 worker 拆分；轮询和 SSE/WebSocket 的外部语义保持不变。

## 9. 可观测性与 OOM 复盘

必须提供以下指标：

- `process_resident_memory_bytes`、`go_memstats_heap_alloc_bytes`、GC pause、goroutine 数、FD 数。
- `octagon_active_attempts`、`octagon_active_scoring_jobs`、队列深度、拒绝数、lease 超时数。
- 每个 attempt 的输入/输出/事件 bytes、记录数、截断数、峰值 RSS、子进程峰值 RSS、持续时间。
- `octagon_oom_kill_total`（读取 cgroup memory.events 或 systemd 事件）、worker 重启次数、重试次数。
- 事件写入延迟、segment flush、SQLite busy/锁等待和 checkpoint 时间。

告警阈值建议：服务 RSS 达预算 70%/85%，队列深度达 70%，单 attempt 达 80% 预算，cgroup `oom` 非零立即告警。保留资源指标的 15 分钟窗口，达到阈值时限频采集 heap/profile。堆快照可能含凭据与业务文本，不能假定可自动脱敏；仅存放到受限目录，设置短保留期，分享前审查。

## 10. 分阶段实施

### Phase 0：止血与基线（1 周）

1. 把线上服务放入专用 Docker/systemd unit，明确 `MemoryMax`、CPU、TasksMax、Restart=on-failure。
2. 在 Python 版本补充 RSS、队列、事件 bytes、子进程和 OOM 指标；对 evaluator JSONL 改为分页/迭代读取的最小修复。
3. 固定 API/OpenAPI、SQLite schema、典型任务集和内存压测基线。

**出口条件**：能复现并记录 8/16/32 并发下的内存曲线；OOM 不再杀宿主机用户 session 中的主服务。

### Phase 1：Go 基础壳与读路径（2 周）

1. 建立 Go module、配置、日志、指标、healthz、repository、migration。
2. 实现只读 API（env/task/run/attempt/score/events 分页），与 Python 做 contract test。
3. 实现旧 JSONL/新 segment 双格式 reader，禁止一次性全量加载。

**出口条件**：只读流量灰度 10%，响应 schema 与 Python 一致，RSS 在大事件文件上保持常数级增长。

### Phase 2：durable queue 与 scoring worker（2–3 周）

1. 实现 job lease、重试、reaper、幂等 commit。
2. 引入 Python scorer sidecar；评分输入使用 manifest + 文件引用。
3. 实现全局/每类 worker admission、segment writer 和 artifact quota。

**出口条件**：杀掉任意 worker 后 job 可恢复；重复投递不重复写分；评分峰值受预算限制。

### Phase 3：execution worker 与 CLI adapters（3–4 周）

1. 迁移 CLI adapter 公共执行框架和 claude/codex。
2. 接入 cancellation、子进程组、stdout 流式落盘和 per-attempt 预算。
3. blade/dsh 通过 bridge 接入，保留原协议行为。

**出口条件**：同一固定任务集结果与 Python 差异在允许范围内（状态/分数/事件计数均有报告）；超时和 Stop 不遗留进程。

### Phase 4：wire、分析和生产切换（2–3 周）

1. 迁移 wire collector、脱敏、manifest 和恢复；分析/推荐等低频功能先调用 Python sidecar。
2. Go/Python 双跑：同一 run 的输入 hash、状态转移、分数和资源峰值对比。
3. 5%→25%→50%→100% 流量灰度；保留一键切回 Python API 和旧 worker。

**最终出口条件**：连续 7 天无未解释 OOM；32 并发压测服务进程 RSS P95 < 1 GiB，单 attempt 超预算会被拒绝/终止且不影响 API；重启恢复率 100%。

## 11. 测试与验收矩阵

- **契约**：所有现有 API 响应、错误码、分页、SSE/WS 事件通过 golden tests。
- **状态机**：queued/running/timeout/cancelled/scoring/rejudge 的并发竞态、重复请求和服务重启。
- **资源**：1 MiB、100 MiB、1 GiB、超限 JSONL；长 thinking、超长工具参数、巨大 stdout；验证内存不随文件大小线性增长。
- **故障**：SQLite busy、磁盘满、sidecar 崩溃、agent 卡死、SIGTERM 无响应、cgroup OOM、网络中断。
- **安全**：路径穿越、header/env 注入、凭据不落日志、不把受限 workspace 复制到 API 内存。
- **性能**：API p95、enqueue 延迟、事件吞吐、评分吞吐、GC pause、SQLite 锁等待。

## 12. 主要风险与取舍

- **Python scorer 仍可能单次占用数 GiB**：必须通过 sidecar cgroup/timeout 隔离；Go 进程轻量不能掩盖 scorer 泄漏。
- **SQLite 写锁**：先采用短事务、WAL、单写队列和批量 segment metadata；若指标显示锁等待持续超阈值再迁移 PostgreSQL。
- **事件语义差异**：先保留原始事件和 compatibility normalizer，Go 只替换运输/存储；语义归一化需 golden corpus 验证。
- **一次性大迁移风险高**：按读路径→评分→执行→wire 顺序迁移，每阶段可独立回滚。
- **容器资源配置漂移**：将 Docker/systemd 资源限制纳入部署仓库和启动自检，启动时若检测到无 memory boundary 则告警并拒绝生产模式。

## 13. 第一批可执行任务

1. 导出当前 FastAPI OpenAPI 与 SQLite schema，提交兼容基线。
2. 为 Python 线上版本加 RSS/子进程/事件 bytes 指标，确认 9 月 28 日 OOM 的复现路径。
3. 初始化 Go module 和 `internal/repository`，先实现只读 attempts/events 分页。
4. 定义 `EventSink`、`JobQueue`、`ResourceBudget`、`Adapter` 接口及错误码。
5. 实现 segment writer/reader 和 1 GiB JSONL 内存回归测试。
6. 建立 `python-runner` sidecar，先迁移一个 example env 的 scorer。
7. 配置 1 个 Go score worker 灰度运行，与 Python scoring_queue 双写比对。


## 14. 预算与兼容性补充约束

以上内存和吞吐数字均为待验证的验收目标，不是已测量结果；8/16/32 并发为压测梯度，不能直接作为 14 GiB 主机的生产默认配置。该主机建议初始只开放 2 个执行槽、1 个评分槽，分别测量各 agent/env 的峰值后调整：

`API + worker 控制开销 + Σ执行槽预算 + Σ评分槽预算 + wire/文件缓存余量 + 桌面及系统预留 ≤ 主机可用预算`

初始可给 API 512 MiB、worker 控制进程合计 512 MiB、执行池合计 4 GiB、评分池 2 GiB，余量留给系统、浏览器及页缓存；若实际 scorer 需要更高预算，应减少执行并发或迁移到独立机器。每个池使用独立 cgroup，避免把整个进程树放在同一个可被整体杀死的限制内。内存不足时暂停领取任务，不能靠 swap 或增加重试维持吞吐。

Python scorer 的既有签名接受 `trace: list`，文件引用本身不能让旧 scorer 自动流式化。兼容 runner 暂时保留受限全量加载，超限必须返回明确基础设施错误；另行设计 v2 iterator/分页 scorer 协议，逐个 env 迁移。`core.py` 涉及有状态工具调用，应按 attempt/session 保持隔离与串行语义，不能每次调用新进程导致状态丢失。

worker 使用至少一次投递语义与幂等结果提交，不承诺 agent 外部副作用恰好一次。lease 配合递增 fencing token，过期 worker 不得提交；重领执行作业前先核对原进程/容器/session，确认其终止或可恢复，再决定重试。评分重试与执行重试必须分开。

迁移时每个 run 指定唯一 owner（Python 或 Go）。线上影子比对默认只读或独立数据库，不能让两个调度器同时领取同一 attempt；双跑真实 agent 会产生重复成本与外部副作用，只在隔离测试任务中启用。数据库仅做增量兼容变更，并验证旧版可读取后才灰度；回滚先停领新任务、排空或移交 lease，再切流量。

当前全量列表接口改分页需要与前端同步，不能宣称零改动兼容。旧路由保持原响应契约且设置明确请求上限，新分页路由由前端按功能逐步接入；超过上限返回可处理错误，禁止静默截断。实施前还需盘点 research/iteration、cost ledger、provenance、normalization、insights 和 rubric evolution 等非核心功能，逐项明确原实现代理、Go 迁移或延期，避免切换时遗漏。

工期为初步工作量范围，取决于投入人数和兼容覆盖；每阶段以出口测试通过为准。当前只交付设计，不修改线上配置、不启动迁移，也未运行性能测试。
