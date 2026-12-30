# Layer 2 设计方案：BYOA 分布式 AI 深度试跑（Leader + 多快速视觉 Worker）

## 1. 背景与目标

`app-audit` 的 **Layer 1**（`browser_crawl` / `api_redteam` / `static_source`）是 20~60 秒的确定性只读扫雷，能稳定抓出跨角色越权、静态绕过强类型客户端、常驻报错条、隐藏 400 查看链接等问题。但它刻意不做真实写操作，因此测不到两类最致命的业务缺陷：

1. **业务边界与算账自相矛盾**：例如界面明写「这张储值卡还剩 ¥12（本金 ¥0 / 赠送 ¥12）」，用户输入 `12` 点确认却弹「储值余额不足」；或者散客明细已有 5 笔，顶部「今日对账」却显示 `0 台车`。
2. **需求减法与凭空卡点（Layer 3）**：未要求的模块/假功能、违背原始需求的必填项卡点。

为了既能抓到这类深水 Bug，又不让评测服务端背负昂贵的强模型账单，**Layer 2 采用参考 Towery 的 BYOA（Bring Your Own Agent）分布式执行节点架构**：

- **Hub（`app-audit` 服务端）**只管节点配对、任务编排、状态聚合、截图托管与评分合并，**不配置上游 LLM Key**；
- **用户本机（Runner 节点）**通过一条配对命令接入 Hub，直接复用用户本机已登录的 **`claude`、`codex`、`agy`、`opencode`** 与本地 Playwright/Chrome 浏览器；
- 强模型担任 **Leader**（规划边界任务 + 终审定级），若干快速视觉模型/执行器担任 **Workers**（并发操控 Playwright 真实点测、逐步截图并识别异常）。

---

## 2. 节点接入与网络边界（参考 Towery）

### 2.1 一键配对流程（纯出向，零公网端口）
1. 用户在 `app-audit` Web 控制台 **「执行节点」** 页点击 **「+ 接入本机」**，Hub 生成 15 分钟有效的一次性配对码 `AUDIT_ENROLL_CODE`（服务端仅存 SHA-256 哈希，不落明文），展示一行可复制命令：
   ```bash
   curl -fsSL http://<app-audit-hub>/install-runner.sh | AUDIT_ENROLL_CODE=xxxx sh
   ```
2. 本机执行 `install-runner.sh`（脚本全函数包裹防半截执行、校验 OS/Arch 与非 root、不打印配对码）：
   - 从 Hub 拉取轻量 Python Runner 包（`GET /api/runners/bundle.tar.gz`）安装至 `~/.octagon-app-audit/`；
   - 自动探测本机可用的 CLI（`claude`、`codex`、`agy`、`opencode`）与 Playwright/Chrome 环境；
   - 用 `AUDIT_ENROLL_CODE` 调用 `POST /api/runners/enroll` 换取持久 `machine_token`（以 `0600` 权限写入 `~/.octagon-app-audit/machine.json`）；
   - 启动纯出向常驻进程（心跳每 15 秒 + 轮询领单每 3 秒）。

### 2.2 网络可达性提示与 1 秒预检（0 Token 保护）
- **显式前置要求**：执行节点（个人电脑）需要能同时访问 **Hub** 与 **被测制品地址（`base_url`）**（例如同一内网、VPN 或预览域名）。控制台在接入页与发起体检页均给出清晰提示。
- **Pre-flight 连通性预检**：Runner 认领 Layer 2 任务后，**在调用任何 Leader/Worker 模型之前**，先携带 `gateway_cookie` 对 `target.base_url` 执行 1 秒轻量可达性探测；若网络不可达或返回 5xx，立即快速失败并提示更换节点或检查网络，**避免浪费任何模型 Token**。

### 2.3 共享节点池（当前阶段无用户系统）
- 现阶段 `app-audit` 不引入用户账号体系，所有已接入的在线节点统一归入共享池供任意体检选用；
- 每个节点支持独立配置 **最大并发数（`max_concurrency`）** 与 **一键暂停/恢复接单（`paused`）**，随时可停接新任务。

---

## 3. 三段式执行流水线（Leader + 并行 Vision Workers）

```text
Layer 1 完成（基础地图：账号、菜单、源码/蓝图摘要、已有缺陷）
  │
  ▼  [0. Pre-flight] 1 秒连通性预检（失败即终止，0 Token 损耗）
  │
  ▼  [1. Leader 规划]（强模型 CLI：claude / codex / agy / opencode，1 次）
  │    输入：原始需求 + 账号角色 + Layer 1 发现 + 页面/蓝图摘要
  │    输出：3~6 张互不冲突的 TestMission 任务卡，显式覆盖：
  │          · 业务主流程写入与刷新持久化
  │          · 余额/次数/状态边界值（如正好扣完归零、仅剩赠送余额、超额拦截）
  │          · 跨页汇总与明细对账核平
  │          · 撤销回滚与权限隔离
  │          · 需求减法与凭空卡点审查
  │
  ▼  [2. 多视觉 Worker 并发执行]（2~4 路并行，Runner 托管 Playwright + 快速视觉模型）
  │    每步循环（单 Mission 上限 12 步防失控）：
  │      ① Playwright 采集当前页面 PNG 截图 + 精简可交互元素索引 + 本步 HTTP≥400 日志
  │      ② 喂给 Worker 选定的本地快速模型/CLI → 输出结构化下一步动作与视觉观察
  │      ③ Runner 执行动作并沉淀标准 ReproStep（步骤、预期、实际、现场 PNG 截图）
  │
  ▼  [3. Leader 终审定级]（强模型 CLI，1 次）
       汇总所有 Worker 的操作轨迹、截图与异常观察 → 去重、剔除误报、判定 P0/P1/P2 与根因
       → 回传 Hub 自动合并进 AuditReport，五维覆盖度由「仅只读巡检 / 未覆盖」升为「完整覆盖」
```

---

## 4. Hub 与 Runner 通信协议

| 端点 | 鉴权 | 用途 |
| --- | --- | --- |
| `GET /install-runner.sh` | 公开 | 动态填充当前 Hub 地址的一键安装配对脚本 |
| `GET /api/runners/bundle.tar.gz` | 公开 | 下发轻量 Python `local_runner` 运行包 |
| `POST /api/runners/enroll-codes` | 控制台 | 生成 15 分钟一次性 `AUDIT_ENROLL_CODE` 与复制命令 |
| `POST /api/runners/enroll` | `enroll_code` | 节点配对注册，上报 OS/Arch/可用 CLI/Playwright，换取 `machine_token` |
| `POST /api/runners/heartbeat` | `Bearer machine_token` | 节点心跳与能力刷新 |
| `POST /api/runners/poll` | `Bearer machine_token` | 原子认领下一条待执行 `Layer2Job` |
| `GET / PATCH / DELETE /api/runners` | 控制台 | 查看在线节点、调整并发上限、暂停/恢复接单、移除节点 |
| `POST /api/audits/{audit_id}/layer2` | 控制台 | 对已有体检（或新建体检）触发 Layer 2 深度试跑 |
| `GET /api/audits/{audit_id}/layer2` | 控制台 | 查询实时阶段、Mission 卡片进度与执行日志 |
| `POST /api/layer2/jobs/{job_id}/progress` | `Bearer machine_token` | Runner 上报阶段、Mission 状态与实时日志 |
| `POST /api/layer2/jobs/{job_id}/screens` | `Bearer machine_token` | Runner 上传步骤 PNG 截图至 `reports/{audit_id}/screens/` |
| `POST /api/layer2/jobs/{job_id}/complete` | `Bearer machine_token` | Runner 提交终审 Findings，Hub 合并入 `AuditReport` 并重算五维得分 |
