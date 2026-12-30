# Verdict / EvidenceBundle HTTP 契约消费指南（v1）

> 适用接口：`open-agent-octagon` 内核只读投影层（T1.1）  
> 契约版本：`octagon-evidence-bundle-v1`、`octagon-verdict-v1`  
> 消费方：发版门禁 / CI、Skill Studio、Blade Hub、横评看板等上层产品  
> 日期：2026-12-18

---

## 1. 接口总览

所有接口均为 **GET、只读、幂等、零副作用**：不会修改 SQLite、不会改权威分数、不会回写执行态，
可在 `display_only` 部署模式下安全调用。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/attempts/{attempt_id}/evidence` | 获取冻结后的 `EvidenceBundle`（`octagon-evidence-bundle-v1`） |
| GET | `/api/v1/attempts/{attempt_id}/verdict` | 获取只读派生 `Verdict`（`octagon-verdict-v1`） |
| GET | `/api/v1/attempts/{attempt_id}/verdict?baseline_attempt_id={baseline_attempt_id}` | 同时计算相对基线的 Diff（`diff_vs_baseline`） |

- 缺失 `attempt_id`：返回 HTTP `404`。
- 成功：返回 HTTP `200` + 严格符合 `octagon-contracts`（[`contracts/octagon_contracts/`](../../contracts/octagon_contracts/__init__.py)，内核经 `kernel/backend/contracts.py` 导出）的 JSON。
- 向后兼容：历史无 `attempt_provenance`、无 wire manifest、无成本账、无磁盘产物的旧 attempt
  仍可读取；缺字段安全降级为 `coverage: "none"`、`cost.status: "settling"` 等，不会伪造数据。

### 1.1 `GET /api/v1/attempts/{id}/evidence`

返回示例（节选）：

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
    "atif_uri": "file:///app/data/attempts/att_20261218_001/atif/trajectory.json",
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

消费要点：

- `failure_kind` 取值：`null | "infra" | "agent" | "timeout" | "model_integrity"`。
  历史数据库中的 `infrastructure` 等旧值会规范映射为 `"infra"`。
- `evidence.wire_summary.coverage` 严格区分 `full | partial | none`；
  **`none` 表示未采集/无 manifest，不等于“安全零事件”**，消费方不得据此宣称无违规。
- `cost.status`：只有上游独占 key 结算完成（`final` + `ephemeral_run_key`）才为 `settled`；
  其余（含仅有本地估算、无成本账）保持 `settling`，消费端不得把 `settling` 当终值做硬判定。

### 1.2 `GET /api/v1/attempts/{id}/verdict`

返回示例（节选）：

```json
{
  "schema_version": "octagon-verdict-v1",
  "verdict_id": "vrd_att_20261218_001",
  "attempt_id": "att_20261218_001",
  "decision": "block",
  "decision_reason": "L2 hard gate failed: excel_reconciliation_balance",
  "provenance": {
    "env_dir_hash": "sha256:...",
    "task_hash": "sha256:...",
    "agent": "blade-agent",
    "model_verified": "qwen3.8-max",
    "eval_plan_hash": "sha256:...",
    "scorer_version": "rubric-v1"
  },
  "hard_gates": [
    {
      "id": "execution_completed",
      "layer": "L1",
      "status": "passed",
      "probe_certified": true
    },
    {
      "id": "excel_reconciliation_balance",
      "layer": "L2",
      "status": "failed",
      "probe_certified": true,
      "detail": "Sheet 'Summary' row 14 diff = +128.50"
    }
  ],
  "soft_findings": [
    {
      "id": "iteration_requested_change_1",
      "layer": "L3",
      "severity": "warn",
      "detail": "Summary Sheet 摊销汇总 — 未剔除 Cancelled 合同...",
      "score_hint": null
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
  "diff_vs_baseline": null,
  "replay_cmd": "octagon replay --verdict vrd_att_20261218_001"
}
```

- `hard_gates`：确定性门禁（L1 运行时/安全/模型完整性，L2 评分阈值与各维度）。
  每条包含 `status`（`passed` / `failed`）与 `probe_certified`。
- `soft_findings`：L3 语义/评审告警（如 iteration 评审的 requested_changes、评分明细中的告警标记）。
- `requested_changes`：字段与 `backend/iteration/models.py::RequestedChange` 完全对齐。
- 提供 `baseline_attempt_id` 时，`diff_vs_baseline` 复用 `backend/decision_fork.py` 的轨迹对齐逻辑，
  给出 `gate_regressions`、`first_divergence_step`、`cost_delta_usd`、`duration_delta_seconds`。
- `verdict_id` 为确定性投影 ID：`vrd_{attempt_id}`；重复调用返回完全一致的结果。

---

## 2. 四态决策语义（`decision`）

| `decision` | 触发条件 | 是否阻断发版 | 消费方动作 |
|---|---|---|---|
| `pass` | 全部 L1/L2 硬门禁通过，且无 L3 告警 | 否 | 放行，记录 `verdict_id` 归档 |
| `warn` | L1/L2 硬门禁全部通过，但存在 `soft_findings`（L3 语义/评审告警），或存在未认证的非阻断失败 | **否（不拦截，但需知晓确认）** | 允许继续，输出告警摘要并要求人工/PR 确认 |
| `block` | 任一 `probe_certified: true` 的 L1/L2 硬门禁失败（含安全否决、模型完整性违规） | **是** | 立即失败流水线 / 拒绝发版，附带 `hard_gates` 失败明细与 `requested_changes` |
| `infra_error` | 执行或上游基础设施故障（`failure_kind == "infra"`，兼容旧值 `infrastructure` 及 `sandbox_unavailable` / `disk_exhausted` / `scoring_failed` 等基础设施状态） | 否（不计能力退化） | 自动重试该 attempt/流水线，**严禁当作 `block` 记入能力失败率** |

关键判据顺序：

1. `failure_kind == "infra"` 时 **最高优先级** 直接输出 `decision = "infra_error"`，即使同时存在失败门禁也不会被误判为 `block`；
2. 否则只要存在 `status == "failed"` 且 `probe_certified == true` 的硬门禁 → `block`；
3. 否则若存在 L3 `soft_findings`（或未认证失败门禁）→ `warn`；
4. 否则 → `pass`。

历史兼容注意：

- 无 `attempt_provenance` 的老数据仍可投影，`provenance` 中缺失锚字段为 `null`，不会报错。
- `requested_changes` 映射自 `iterations.jsonl` / `private_eval/submissions/*/product-review.json`（或根级 `product-review.json`）。

---

## 3. CI 门禁接入示例

### 3.1 Shell + jq（推荐：明确区分四态与退出码）

```bash
#!/usr/bin/env bash
set -u

BASE_URL="${OCTAGON_BASE_URL:-http://127.0.0.1:8100}"
ATTEMPT_ID="${1:?usage: verdict-gate.sh <attempt_id> [baseline_attempt_id]}"
BASELINE_ID="${2:-}"

QUERY=""
if [ -n "$BASELINE_ID" ]; then
  QUERY="?baseline_attempt_id=${BASELINE_ID}"
fi

TMP="$(mktemp)"
HTTP_CODE="$(curl -sS -o "$TMP" -w '%{http_code}' \
  "${BASE_URL}/api/v1/attempts/${ATTEMPT_ID}/verdict${QUERY}")"

if [ "$HTTP_CODE" != "200" ]; then
  echo "ERROR: verdict API returned HTTP ${HTTP_CODE}" >&2
  cat "$TMP" >&2
  exit 2
fi

DECISION="$(jq -r '.decision' "$TMP")"
REASON="$(jq -r '.decision_reason' "$TMP")"

case "$DECISION" in
  pass)
    echo "PASS: ${ATTEMPT_ID} (${REASON})"
    exit 0
    ;;
  warn)
    echo "WARN (non-blocking, needs acknowledgement): ${ATTEMPT_ID} — ${REASON}"
    jq -r '.soft_findings[]? | "  - [\(.severity)] \(.id): \(.detail)"' "$TMP"
    exit 0
    ;;
  block)
    echo "BLOCK: ${ATTEMPT_ID} — ${REASON}" >&2
    echo "Failed hard gates:" >&2
    jq -r '.hard_gates[]? | select(.status=="failed") | "  - [\(.layer)] \(.id) (probe_certified=\(.probe_certified)): \(.detail // "")"' "$TMP" >&2
    echo "Requested changes:" >&2
    jq -r '.requested_changes[]? | "  - [\(.priority)] \(.area): \(.request)"' "$TMP" >&2
    exit 1
    ;;
  infra_error)
    echo "INFRA_ERROR (retryable, not an agent failure): ${ATTEMPT_ID} — ${REASON}" >&2
    # CI 可在此触发重试；以独立退出码与能力阻断区分
    exit 3
    ;;
  *)
    echo "UNKNOWN decision: ${DECISION}" >&2
    exit 2
    ;;
esac
```

注意：`infra_error` 使用退出码 `3`（可重试），不要与 `block` 的退出码 `1` 合并，
避免把评测机/上游 502 或磁盘故障记成 Agent 能力退化。

### 3.2 Python 消费示例（含 Schema 校验与基线回归）

```python
import json
import sys
import urllib.request

from backend.contracts import Verdict

def fetch_verdict(base_url: str, attempt_id: str, baseline_id: str | None = None) -> dict:
    url = f"{base_url.rstrip('/')}/api/v1/attempts/{attempt_id}/verdict"
    if baseline_id:
        url += f"?baseline_attempt_id={baseline_id}"
    with urllib.request.urlopen(url, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))

def gate(base_url: str, attempt_id: str, baseline_id: str | None = None) -> int:
    payload = fetch_verdict(base_url, attempt_id, baseline_id)
    verdict = Verdict.model_validate(payload)  # 严格契约校验
    if verdict.decision == "block":
        print("BLOCK:", verdict.decision_reason, file=sys.stderr)
        return 1
    if verdict.decision == "infra_error":
        print("INFRA_ERROR (retry):", verdict.decision_reason, file=sys.stderr)
        return 3
    if verdict.decision == "warn":
        print("WARN (ack required):", verdict.decision_reason)
        return 0
    return 0

if __name__ == "__main__":
    raise SystemExit(gate(sys.argv[1], sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None))
```

### 3.3 影子模式接入建议

Phase A 阶段可先将 CI 门禁跑在影子模式：

1. 拉取 `GET /api/v1/attempts/{id}/verdict` 并校验 `octagon-verdict-v1`；
2. 将完整 JSON 作为构建产物归档（保留 `verdict_id` 与 `replay_cmd`）；
3. 仅记录 `block / infra_error / warn` 统计与误杀情况，不直接拦住发版；
4. 确认 `infra_error` 全部走重试且不被计入能力失败后，再切换为退出码阻断。
