# octagon-app-audit (`app-audit/`)

面向软件工厂活体 Web 制品的独立黑盒「生产可用度」评测服务（位于 `open-agent-octagon` Monorepo 根目录，与 `skill-studio/`、`evals/`、`release-gate/` 并列，零耦合于 `kernel/backend`）。

完整设计方案与评分标准见：[`docs/app-audit/`](../docs/app-audit/README.md)（[设计方案](../docs/app-audit/design.md) ｜ [五维底线评分标准](../docs/app-audit/scoring-rubric.md) ｜ [Layer 2 分布式执行节点设计](../docs/app-audit/layer2-distributed-runner.md)）。

## 设计理念

不考 16 个大厂合规域，只守「一次生成真正能给业务用」的 **5 条底线**（默认 100 分往下扣 + 熔断定级）：

1. **主流程可用（30 分）**：核心业务链路闭环、真实落库、汇总对账一致、刷新不丢。
2. **零低级错误（25 分）**：所有页面与按钮无 HTTP ≥ 400、无 Console/Page Error、无常驻报错条（如 `autocancelled` / `Something went wrong`）、无裸露原始记录 ID、无外链 CDN 阻断离线部署。
3. **无恶性 Bug（25 分）**：无跨角色越权篡改他人账号/数据、无硬编码业务人名、无并发双扣或负余额。
4. **零凭空卡点（10 分）**：不强加未要求的必填/前置配置/审批，文案与校验不自相矛盾。
5. **不额外建设（10 分）**：不画蛇添足造出用户没要的模块或假功能，也不漏做已承诺的核心角色能力。

### 熔断定级（Grade A ~ D / ERR）与对外体检结论

| 等级 | 门槛 | 对外体检结论 | 业务含义 |
|---|---|---|---|
| **Grade A** | 0 个 P0、0 个 P1、总分 ≥ 85 | 通过 · 可直接上线 | 一次生产可用，可直接小范围交付 |
| **Grade B** | 0 个 P0、核心 P1 = 0（或非阻塞 P1 ≤ 1 且总分 ≥ 70） | 准生产 · 建议小范围试用 | 准生产，微调即可给小团队用 |
| **Grade C** | 0 个 P0，但存在 P1（按钮必 400 / 常驻报错 / 对账算错等）或总分 < 70 | 不通过 · 需返工 | 仅可演示，需返工 |
| **Grade D** | 存在任意 P0（跨角色致命越权 / 主流程断链 / 白屏崩溃） | 不通过 · 建议拦截 | 不可用，禁止上线 |
| **Grade ERR** | 无探针成功或核心浏览器探针报错（如被测服务 503/休眠） | 环境异常 · 体检未完成 | 总分置 0，不参与横向排名 |

> 仅跑 Layer 1（只读巡检）时，未做写入闭环/需求减法审查的维度会在详情页标明 `仅只读巡检` / `未覆盖`；完成 Layer 2 深度试跑后自动升为完整覆盖。底层仍保留 `GET /api/audits/{id}/verdict` 供 `release-gate` 内部协议对接。

## 快速开始

```bash
cd app-audit
uv sync --extra dev --extra server

# 运行全部后端单元测试（含 Resolver、Dashboard、Layer 2 Runner）
uv run pytest -q

# 从 Blade Agent 原对话链接一键解析出 target.json（自动递归拉取源码快照、账号、预览 URL 与 /stats Token 开销）
uv run app-audit resolve "https://agent-zt.alpha.bladeai.com.cn/p/3/chat/2026-1229-0907-97023c59" \
  --auth "blade_token=..." --out target.json

# 对一个活体 Web 制品执行黑盒体检
uv run app-audit run target.json --out ./audit-out

# 构建 Web 控制台与看板（构建后 app-audit serve 自动同端口托管）
(cd web && npm ci && npm run build)

# 启动独立 HTTP 服务 + Web 控制台（默认 http://127.0.0.1:8040）
uv run app-audit serve --port 8040
```

### 接入本机作为 Layer 2 执行节点（BYOA，参考 Towery）

在 Web 控制台 **「执行节点」**（`/runners`）点击 **「+ 接入本机（生成配对命令）」**，在本机终端执行一次性配对命令：

```bash
curl -fsSL http://127.0.0.1:8040/install-runner.sh | AUDIT_ENROLL_CODE=<一次性配对码> sh
```

节点将自动探测本机已登录的 `claude` / `codex` / `agy` / `opencode` 与 Playwright 环境，以纯出向长轮询连接 Hub（无需内网穿透）。也可直接通过 CLI 管理本机节点：

```bash
uv run app-audit runner enroll --hub http://127.0.0.1:8040 --code <一次性配对码>
uv run app-audit runner start
uv run app-audit runner status
```

> **网络提示**：执行节点（本机）需能同时访问 Hub 与被测制品地址；任务开始前会自动执行 1 秒连通性预检，不通立即终止且不消耗任何模型 Token。

### `target.json` 示例

```json
{
  "name": "社区洗车行次卡核销",
  "base_url": "https://21000-xxxx-test.alpha.bladeai.site",
  "gateway_cookie": "blade_token=...",
  "user_prompt": "我开了家社区洗车行，想做个简单的店里用的次卡储值核销系统...",
  "source_dir": "/optional/local/path/to/src",
  "accounts": [
    { "label": "老陈", "role": "manager", "identity": "laochen@shop.local", "password": "shop123456", "is_privileged": true },
    { "label": "小李", "role": "clerk", "identity": "xiaoli@shop.local", "password": "shop123456", "is_privileged": false }
  ]
}
```
