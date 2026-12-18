# 平台能力拆分架构与三契约接口规范（v1）

> **日期**：2026-12-18  
> **状态**：Draft（架构与契约基线）  
> **关联战略文档**：[`docs/reports/261218-octagon-strategic-evolution.md`](../../reports/261218-octagon-strategic-evolution.md)  
> **适用仓库**：`open-agent-octagon`、`open-agent-octagon-go`、`open-octagon-evals`、`agent-octagon-representative-envs`、`blade-hub`（消费方）

---

## 1. 背景与目标

### 1.1 要解决的问题
当前 `open-agent-octagon` Python 主仓承载了过多耦合职责（~73K LOC）：
- **底层执行与上层业务混在一起**：多 Agent 调度、沙盒、Wire 抓包、横评前端、`skill_eval/`（独立 Worker + 抢同一个 SQLite 锁）、已冻结的 `rubric_evolution/`（5,318 行）全部堆在一个进程内；
- **Go 重构缺少清晰边界**：`open-agent-octagon-go` 旨在解决 Python 主仓过重与并发瓶颈，但若没有标准边界契约，容易陷入“逐行重写历史包袱”的泥潭；
- **上层业务扩展受阻**：无论是对接 `blade-hub` 的资产评测（`skill / solution / plugin / miniapp`）、Blade Agent 发版门禁，还是 LLM Gateway 性价比路由，目前都缺少一份只读、稳定、可被机器消费的裁决输出。

### 1.2 核心策略（「切法 2」：先钉契约、再瘦主仓、后拆产品）
1. **先钉死三张标准数据契约**：`RunSpec` → `EvidenceBundle` → `Verdict`；
2. **瘦身主仓并剥离历史冻结代码**：让 `open-agent-octagon` 回归“薄而硬的执行采集内核 + 横评看板”；
3. **以契约为验收标尺验证 `open-agent-octagon-go`**：Go 版只承接轻量高并发执行与采集内核，通过契约测试即可灰度接管；
4. **解耦 `skill_eval/` 面向 `blade-hub` 独立演进**：通过 HTTP 契约调用内核，彻底消除 SQLite 抢锁并解锁全 7 家 Agent。

### 1.3 明确非目标
- **不做一次性物理大拆仓**：先拆数据/进程/协议边界，稳定后再按需拆仓；
- **不把软件工厂编排或 Blade OS 交互工作台放进 Octagon 内核**：它们永远只是 API 消费方；
- **不复活已冻结的 `rubric_evolution/`**。

---

## 2. 目标拓扑与四层职责边界

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│                        上层业务消费方（独立项目 / 独立 DB）                     │
│  ┌───────────────┐  ┌──────────────────┐  ┌──────────────┐  ┌─────────────┐  │
│  │ Octagon横评台 │  │  Skill Studio    │  │ 发版门禁/CI  │  │ Blade OS /  │  │
│  │ (薄前端看板)  │  │ (对接 blade-hub) │  │ (BA/模型准入)│  │ 下一代工作台 │  │
│  └───────┬───────┘  └────────┬─────────┘  └──────┬───────┘  └──────┬──────┘  │
└──────────┼───────────────────┼───────────────────┼─────────────────┼─────────┘
           └───────────────────┴─────────┬─────────┴─────────────────┘
                                         │ HTTP / JSON（仅通过 3 张标准契约）
                                         │ ① RunSpec   ② EvidenceBundle   ③ Verdict
┌────────────────────────────────────────▼─────────────────────────────────────┐
│                             底层共享内核层（中立 / 无业务态）                   │
│  ┌────────────────────────────┐      ┌──────────────────────────────────┐    │
│  │ 1. 执行与采集内核           │      │ 2. 裁决与评分内核                 │    │
│  │ open-agent-octagon (短期)   │ ───► │ open-octagon-evals               │    │
│  │ open-agent-octagon-go(中期) │      │ • L1/L2 硬校验门禁 (红灯)         │    │
│  │ • 7家Agent + Docker沙盒     │      │ • L3 受约束LLM取证 (黄灯)         │    │
│  │ • Wire抓包 + ATIF-v1.7      │      │ • Probe 探针自检 (评分器单测)     │    │
│  │ • 真实账单 + Provenance四锚 │      │ • 输出只读 verdict.json           │    │
│  └─────────────┬──────────────┘      └────────────────┬─────────────────┘    │
│                │                                      │                      │
│                └──────────────┐        ┌──────────────┘                      │
│                               ▼        ▼                                     │
│             ┌──────────────────────────────────────────┐                     │
│             │ 3. 场景与探针资产库                        │                     │
│             │ agent-octagon-representative-envs        │                     │
│             │ • 业务场景 + 验收脚本 + 已知好/坏 Probe    │                     │
│             └──────────────────────────────────────────┘                     │
└──────────────────────────────────────────────────────────────────────────────┘
```

### 各层铁律
- **执行与采集内核**：只管按 `RunSpec` 隔离运行并产出不可变 `EvidenceBundle`；**绝不参与打分与裁决**。
- **裁决与评分内核**：只读 `EvidenceBundle` 与版本化 `Env`，产出只读 `Verdict`；**绝不回写执行态、绝不修改权威分数**。
- **场景与探针资产库**：纯版本化资产，每个可进硬门禁的维度必须配备已知好/坏 **Probe 探针**（评分器的单元测试）。
- **上层业务消费方**：禁止直连内核 SQLite、禁止 import 内核内部模块，一律走 HTTP 契约。

---

## 3. 三张核心边界契约规范（v1）

### 3.1 契约一：`RunSpec`（上层产品 → 执行内核）

定义“要跑什么、用什么资产、在什么边界约束下跑”。

```json
{
  "schema_version": "octagon-run-spec-v1",
  "run_id": "run_20261218_001",
  "target": {
    "agent": "blade-agent",
    "model": "qianwen/qwen3.8-max",
    "policy_mode": "eval_unrestricted"
  },
  "env_ref": {
    "name": "gdpval-prepaid-amortization-official",
    "version": "git:a1b2c3d",
    "task_ids": ["task_001"]
  },
  "assets": [
    {
      "kind": "skill",
      "source": "blade-hub",
      "asset_id": "finance-amortization",
      "snapshot_hash": "sha256:9f86d081..."
    }
  ],
  "budget": {
    "timeout_seconds": 900,
    "max_cost_usd": 2.0,
    "repeats": 1
  },
  "baseline_verdict_id": "vrd_20261210_baseline",
  "metadata": {
    "caller": "blade-agent-ci",
    "trigger": "pr#142"
  }
}
```

**关键字段说明**：
- `assets[]`：原生支持 `kind: "skill" | "solution" | "plugin" | "miniapp"`，与 `blade-hub` 资产模型一一对应；`snapshot_hash` 保证不可变复现。
- `target.policy_mode`：`eval_unrestricted`（评测全权限）vs `prod_sandbox`（生产最小权限），便于后续度量“松绑增益”。
- `baseline_verdict_id`：可选，指向基线判决书，供裁决层直接计算回归 Diff 与成本增量。

---

### 3.2 契约二：`EvidenceBundle`（执行内核 → 裁决内核）

与现有 `backend/provenance.py`（`octagon-attempt-provenance-v1`）及 ATIF-v1.7 完全向后兼容。

```json
{
  "schema_version": "octagon-evidence-bundle-v1",
  "attempt_id": "att_20261218_001",
  "run_id": "run_20261218_001",
  "execution_status": "completed",
  "failure_kind": null,
  "provenance": {
    "schema_version": "octagon-attempt-provenance-v1",
    "env_dir_hash": "sha256:...",
    "task_hash": "sha256:...",
    "input_snapshot_ref": "sha256:...",
    "agent": "blade-agent",
    "agent_cli_version": "2612.0.0b41",
    "model_declared": "qianwen/qwen3.8-max",
    "model_verified": "qwen3.8-max",
    "model_integrity": "verified"
  },
  "evidence": {
    "atif_uri": "file:///app/data/attempts/att_20261218_001/trajectory.atif.json",
    "artifacts_dir": "file:///app/data/attempts/att_20261218_001/workspace_frozen",
    "artifacts_manifest_hash": "sha256:...",
    "wire_summary": {
      "coverage": "full",
      "claims_checked": 4,
      "unverified_claims": 0,
      "security_events": []
    }
  },
  "cost": {
    "source": "upstream_usage",
    "status": "settled",
    "total_usd": 0.142,
    "prompt_tokens": 28400,
    "completion_tokens": 6120,
    "duration_seconds": 84.5
  }
}
```

**关键约束**：
- `failure_kind` 显式区分 `null | "infra" | "agent" | "timeout" | "model_integrity"`：基础设施故障（如网关 502）**禁止进入能力失败统计与硬门禁误杀**。
- `evidence.wire_summary.coverage` 严格区分 `"full" | "partial" | "none"`，杜绝把“未采集”误当成“安全零事件”。
- `cost.source` 与 `status` 保持“宁可标 `settling` 也不写偏小的假数”原则。

---

### 3.3 契约三：`Verdict`（裁决内核 → 所有上层产品）

一份只读、版本化、可复现的判决书，直接复用 `backend/iteration/models.py` 的 `RequestedChange` 结构。

```json
{
  "schema_version": "octagon-verdict-v1",
  "verdict_id": "vrd_20261218_001",
  "attempt_id": "att_20261218_001",
  "decision": "block",
  "decision_reason": "L2 hard gate failed: excel_reconciliation_balance",
  "provenance": {
    "env_dir_hash": "sha256:...",
    "task_hash": "sha256:...",
    "agent": "blade-agent",
    "model_verified": "qwen3.8-max",
    "eval_plan_hash": "sha256:...",
    "scorer_version": "evals-v2.1"
  },
  "hard_gates": [
    {
      "id": "runtime_artifact_readable",
      "layer": "L1",
      "status": "passed",
      "probe_certified": true
    },
    {
      "id": "excel_reconciliation_balance",
      "layer": "L2",
      "status": "failed",
      "probe_certified": true,
      "detail": "Sheet 'Summary' row 14 diff = +128.50 (expected 0.00)"
    }
  ],
  "soft_findings": [
    {
      "id": "report_clarity",
      "layer": "L3",
      "severity": "warn",
      "detail": "第 3 节缺少异常科目说明（证据：output.docx §3）",
      "score_hint": 78
    }
  ],
  "requested_changes": [
    {
      "priority": "high",
      "area": "Summary Sheet 摊销汇总",
      "problem": "未剔除状态为 Cancelled 的合同导致总额多计 128.50",
      "request": "汇总前按 status != 'Cancelled' 过滤明细行",
      "acceptance_signal": "Summary 与 Detail 差额归零且无公式报错"
    }
  ],
  "diff_vs_baseline": {
    "baseline_verdict_id": "vrd_20261210_baseline",
    "gate_regressions": ["excel_reconciliation_balance"],
    "first_divergence_step": 14,
    "cost_delta_usd": 0.031,
    "duration_delta_seconds": 12.0
  },
  "replay_cmd": "octagon replay --verdict vrd_20261218_001"
}
```

**四态裁决语义（`decision`）**：
- `pass`：所有 L1/L2 硬门禁通过，且无高优告警；
- `warn`：L1/L2 硬门禁全部通过，仅 L3 语义检查或成本/耗时有黄灯波动（不拦发版，需知晓确认）；
- `block`：任一 `probe_certified: true` 的 L1/L2 硬门禁失败或踩安全否决轴（阻断发版）；
- `infra_error`：执行/上游基础设施故障，自动重试，不计入能力退化。

---

## 4. 最小接口面约定

### 4.1 执行内核 API（Python 主仓 & `open-agent-octagon-go` 共同实现）
- `POST /v1/runs`：提交 `RunSpec`，返回 `run_id` / `attempt_ids`；
- `GET /v1/attempts/{attempt_id}/evidence`：获取冻结后的 `EvidenceBundle`；
- `GET /v1/attempts/{attempt_id}/verdict`：获取只读 `Verdict`（派生投影，零副作用）；
- `POST /v1/verdicts/{verdict_id}/replay`：基于 `provenance` 四锚发起最小复现重跑。

### 4.2 裁决内核接口（`open-octagon-evals`）
- `POST /v1/evaluate`（或 Go 侧 Unix Socket RPC `score`）：输入 `EvidenceBundle` 路径/JSON，返回 `Verdict`；
- `POST /v1/probes/verify`：运行场景的已知好/坏 Probe 探针集，返回各维度的 `probe_certified` 认证结果。

---

## 5. `open-agent-octagon` 主仓瘦身与去耦清单

| 仓库模块 | 处置动作 | 理由与迁移去向 |
|---|---|---|
| `backend/adapters/`、`backend/process/`、`backend/atif/`、`backend/provenance.py`、`backend/cost/`、`backend/model_integrity.py` | **核心保留** | 执行与采集内核的硬资产；作为 Go 版契约对齐的参照基线 |
| `backend/decision_fork.py`、`backend/iteration/`、`backend/experiments/` | **核心保留** | 横评对比、多轮返工原语与矩阵编排底座 |
| `backend/verdict.py`（**新增**） | **新增轻量投影层** | 只读聚合 `provenance + scores + iteration + cost + decision_fork` 输出 `octagon-verdict-v1` |
| `backend/skill_eval/`（22 模块 / ~3.3K LOC） | **冻结主仓新增耦合 → 独立拆出** | 停止向主仓 SQLite 写表；拆为独立 **Skill Studio**（独立 DB + 进程），通过 `/v1/runs` 与 `/v1/attempts/{id}/verdict` 调内核，对接 `blade-hub` |
| `backend/rubric_evolution/`（19 文件 / 5,318 LOC） | **归档移除** | 已按 261127 审计决策 D1 冻结，无数据生产者且存在自证缺陷，移出主仓减负 |
| 历史未接线的冗余分析模块 | **归档移除** | 消除重复事件解析口径，统一收口到 ATIF-v1.7 |

---

## 6. `open-agent-octagon-go` 的契约验收标准

`open-agent-octagon-go` **不需要**复刻 Python 主仓的 `skill_eval/`、重型前端或实验分析代码，只需定位为**轻量高并发执行与采集内核**，满足以下 4 条契约验收即可灰度接管：

1. **输入对齐**：`internal/api/server.go` 接受标准 `octagon-run-spec-v1`；
2. **输出对齐**：运行结束后产出通过 Schema 校验的 `octagon-evidence-bundle-v1`（含 `provenance` 四锚、`events/segments.go` 导出标准 ATIF-v1.7、真实成本与 `failure_kind`）；
3. **裁决对齐**：`internal/scoring/client.go` 调用同一套 `open-octagon-evals`，在相同 `RunSpec` 下产出与 Python 内核一致的 `octagon-verdict-v1`（允许非确定性语义分存在正常方差，L1/L2 硬门禁结论必须 100% 一致）；
4. **基线跑通**：先用 `fake` + `blade-agent` + 1 个代表场景（如 `odysseybench-plus-3-8-0-revenue-report`）跑通端到端契约测试，再按需接入其余 CLI Adapter。

---

## 7. 三阶段实施计划

| 阶段 | 周期 | 核心交付 | 验收标准 |
|---|---|---|---|
| **Phase A：契约落地与主仓止血** | 1 周 | 1. 落地只读 `GET /v1/attempts/{id}/verdict` 投影<br>2. 归档移除 `rubric_evolution/` 等冻结代码<br>3. 为 11 个代表场景中优先 3 个场景各补 3 个 Probe 探针 | BA 发版流水线可直接消费 `verdict.json`（先跑影子模式）；主仓单测全绿 |
| **Phase B：Go 内核契约首测** | 1–2 周 | 1. 为 `open-agent-octagon-go` 补齐 `RunSpec / EvidenceBundle` 适配<br>2. 跑通 Go 内核 + `open-octagon-evals` 端到端契约测试 | 同一个代表场景下，Python 与 Go 内核产出同结构 `EvidenceBundle` 与一致的硬门禁 `Verdict` |
| **Phase C：`skill_eval` 解耦独立** | 2–4 周 | 1. `skill_eval` 独立 SQLite 与进程，不再 import 主仓内部实现<br>2. 评测调用改走 `/v1/runs` + `/v1/attempts/{id}/verdict`（解锁 7 家 Agent）<br>3. 产出对齐 `blade-hub` 的 `Skill Passport`（覆盖 `skill / solution / plugin / miniapp`） | `skill_eval` 独立部署运行，零 SQLite 锁冲突，支持多模型/多 Agent 压测并输出能力卡 |
