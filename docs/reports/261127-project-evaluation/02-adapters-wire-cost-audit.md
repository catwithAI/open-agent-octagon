# 02 — Adapters、Wire 可观测性、ATIF、Cost 与 Conversation 审计

> 审计日期：2026-11-27 · 审计基线：`9c4cfaf` · **状态更新**：2026-11-30（PR #36–#41 已合入 `main`；Phase 5 待合入）
>
> 状态图例：`✅ 已合入 (PR #36–#41)` · `🟡 本 PR 待合入 (Phase 5)` · `🟡 部分完成` · `⬜ 未开始`
>
> 审计范围：`backend/adapters/`、`backend/wire/`、`backend/atif/`、`backend/cost/`、`backend/conversation/`、`backend/normalization/`。

---

## 一、具体 Bug 清单

### 1. [P0 统计失真] HTTP 代理在 Anthropic `message_delta` 上清空输入与缓存 Token — `✅ 已合入 (PR #36: T1.3)`
- **位置**：`backend/wire/sources/http_proxy.py:950-963`
- **根因**：`_UsageProbe._parse_sse_line` 写成 `if usage is not None: self.usage = usage`（整对象替换）。已改为按非 `None` 字段合并。

### 2. [P0 统计失真] Claude Code `result` 事件 Token 2 倍重复计数 & Kimi 成本双计缓存 — `✅ 已合入 (PR #36/#38)`
- **位置**：`backend/adapters/token_usage.py:147-166`、`backend/cost/estimate.py:54-75`
- **状态拆解**：
  1. Claude Code `result_usage_tokens()` 2× 重复计数：`✅ 已合入 (PR #36: T1.3)`。
  2. `cost/estimate.py` 按来源传递 `input_semantics`（解决 Kimi 代理回填 inclusive `prompt_tokens` 重复计费）：`✅ 已合入 (PR #38: T3.2)`。

### 3. [P0 统计失真] 不完整成本账本仍汇报偏低的 `total_cost_usd` — `✅ 已合入 (PR #36: T1.3)`
- **位置**：`backend/cost/ledger.py:387-423`
- **根因**：存在 `missing` 或 `judge_missing` 时未置 `total = None`。已修复。

### 4. [P1 代理资源泄漏] 客户端提前断连导致代理连接与 `inflight` 计数泄漏 — `✅ 已合入 (PR #36: T1.3)`
- **位置**：`backend/wire/sources/http_proxy.py:802-809, 1048-1092`、`backend/wire/proxy_api.py:134-138`
- **根因**：已为 `_stream_body` 与 `forward` 补独立 `try/finally` 释放 `inflight`，并按响应 `Content-Type` / SSE 帧准确判定 `streamed`。

### 5. [P1 沙盒失效] `opencode_family` 与 `dsh` 在 Docker 沙盒中透传宿主机路径与 `127.0.0.1` — `✅ 已合入 (PR #36: T1.3)`
- **位置**：`backend/adapters/opencode_family.py:398`、`backend/adapters/dsh.py:415, 419, 468, 475`
- **根因**：已统一改用 `sandbox.path(workspace)` 与 `sandbox.translate_url(task.env_base_url)`。

### 6. [P1 对等性缺陷] `dsh` 虚报 `iterative_session` & Blade SDK 版 ATIF 恒为空 — `✅ 已合入 (PR #36/#38)`
- **位置**：`backend/adapters/dsh.py:277`、`backend/atif/converters/blade_agent.py`
- **状态拆解**：
  1. `dsh.iterative_session = False`：`✅ 已合入 (PR #36: T1.3)`。
  2. `atif/converters/blade_agent.py` 兼容 `blade_service.py` SDK `{kind, raw}` 格式：`✅ 已合入 (PR #38: T3.2)`。

### 7. [P1 会话泄漏与风暴] `blade_service.py` 异常跳过清理、恢复期 REST 风暴、自动应答无上限 — `✅ 已合入 (PR #38: T3.1B)`
- **位置**：`backend/adapters/blade_service.py`、`backend/adapters/blade/`
- **处理**：按 `progress_poll_interval_seconds` 节流恢复快照并保留完整 token/model/tool；异常路径取消 `monitor_task`、关闭 trace 并清理远端会话；增加 `_MAX_UNEXPECTED_AUTO_ANSWERS=20` 上限并复用会话级 `httpx.AsyncClient`。

### 8. [P1 安全与句柄泄漏] `blade_cli.py` 凭据文件泄漏、Zip-Slip 绕过与 `ConversationTraceWriter` 泄漏 — `✅ 已合入 (PR #36/#38)`
- **位置**：`backend/adapters/cli_common.py`、`blade_cli.py`、`claude_code.py`、`codex.py`、`kimi_code.py`、`opencode_family.py`、`blade_service.py`
- **状态拆解**：
  1. `blade_cli.py` 全项：`✅ 已合入 (PR #36: T1.1)`。
  2. 其余 4 个 CLI Adapter + `blade_service.py` `ConversationTraceWriter` `finally` 关闭：`✅ 已合入 (PR #38: T3.1A / T3.1B)`。

---

## 二、架构问题

1. **7 个 Adapter × 6 个 Wire Normalizer × 6 个 ATIF Converter 巨量代码复制** — `✅ 部分完成 (PR #38: T3.1A / T3.2)`（已抽 `cli_common.py` 并补齐 `kimi-code` Wire Normalizer 与 Blade SDK ATIF）
2. **`blade_service.py` 巨石单体（3,555 → 2,672 LOC）** — `✅ 已合入 (PR #38: T3.1B)`（拆出 `backend/adapters/blade/{artifacts,extraction,interactions}.py`）
3. **事件与 Token 语义缺乏统一契约** — `✅ 大部完成 (PR #38: T3.2)`（7 家 ATIF/Wire 全面对等 + 来源感知成本语义）
4. **新旧两套并行成本系统** — `⬜ 待后续清理`

---

## 三、优先优化建议

1. **消除 Wire 热路径的事件循环阻塞与统一 `_open_sync`** — `✅ 已合入 (PR #37: T2.1 / T2.3)`
2. **修复 4 个 CLI Adapter 的 `stderr` 管道 64KB 死锁** — `✅ 已合入 (PR #38: T3.1A)`
3. **控制进程级缓存增长（`_sealed` / `_ATTEMPT_RUN_CACHE` / `_FINALIZE_LOCKS` / `_EXPECTED_CACHE`）** — `✅ 已合入 (PR #37: T2.1 / T2.3)`
4. **抑制 `blade_service.py` 恢复风暴与 HTTP 连接抖动** — `✅ 已合入 (PR #38: T3.1B)`

---

## 四、高价值功能机会

1. **在各 Adapter 注入 `X-Octagon-Turn-Id` / `X-Octagon-Turn-Index`** — `🟡 本 PR 待合入 (Phase 5: T5.3)`：已为 `claude_code`、`kimi_code`、`opencode_family` 按轮次注入 sanitized `X-Octagon-Turn-Id` / `X-Octagon-Turn-Index` 自定义头，多轮对话 Wire 归因升级为精确轮次关联。
2. **补齐 `kimi-code` Wire Native Normalizer 与 `blade-agent` (SDK) ATIF 解析** — `✅ 已合入 (PR #38: T3.2)`：已实现 7 家 Agent 在 Wire 与 ATIF-v1.7 上的完全对等。
3. **来源自描述的 Token 语义与估算/结算成本漂移对账** — `✅ / 🟡 本 PR 待合入 (PR #38: T3.2 + Phase 5: T5.3)`：`cost/api_view.py` 与 `RunCostCard.tsx` 已支持估算费用 vs 真实结算账单的偏差对账（`drift_usd`、`drift_ratio`、`status`、`by_attempt` 明细）。
