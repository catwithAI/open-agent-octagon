# Probe 探针认证规范与发版门禁迁移边界

> 来源任务：`open-agent-octagon` T1.2（Probe 探针认证框架 & 内置示例场景探针 CI 样板）
> 状态：已从主仓拆出规范基线，待 `octagon-release-gate` 承接裁决门禁职责
> 日期：2026-12-18

---

## 1. 定位与目标

Probe（探针）是 **scorer 的确定性单元测试**：每个可进入硬门禁的评分维度，都必须
同时配备：

- **已知好探针（`expected_pass: true`）**：防止 scorer 误报（把正确产物判失败）；
- **已知坏探针（`expected_pass: false`）**：防止 scorer 漏报（把错误产物判通过），
  且必须明确声明期望命中的失败维度 `expected_failed_dims`。

探针认证过程 **零 LLM、零外网、零 API Key**，只依赖本地 scorer 与离线样本，
因此可以作为每次 PR / 发版的确定性门禁。

目标产出：

1. 对每个探针样本给出 `ok` 布尔结果与失败明细；
2. 对 env 声明的每个评分维度给出 `probe_certified: bool`；
3. 输出机器可消费的 JSON 报告 `octagon-probe-report-v1`；
4. CLI 全部通过 exit 0，任一失败 exit 1 且打印失败明细。

---

## 2. 当前实现（位于 `open-agent-octagon`）

| 文件 / 目录 | 职责 |
|---|---|
| `kernel/backend/probes.py` | 探针清单模型 `ProbeSpec`、执行器 `verify_env_probes(env_dir)`、报告模型 `ProbeReport` / `ProbeResult` / `DimensionCertification` |
| `kernel/scripts/verify_probes.py` | CLI 入口，扫描带 `probes/manifest.yaml` 的 env 并输出 JSON 报告 |
| `envs/example-coding/probes/` | coding 类示例场景的 1 好 + 2 坏离线样本与 `manifest.yaml` |
| `envs/example-tool-use/probes/` | tool-use / skill 类示例场景的 1 好 + 2 坏离线样本与 `manifest.yaml` |
| `kernel/tests/test_probes.py` | 单测：内置探针全绿、报告结构、manifest 校验、CLI exit 0/1 |

**当前不修改**：`backend/main.py`、`backend/api.py`、既有 `envs/*/scorer.py`。
探针框架仅只读调用 scorer 的正式评分接口。

### 2.1 Scorer 真实评分接口

探针执行器严格复用现有 scorer 契约：

```python
score(*, attempt_id, task, env_db, trace, final_state, data_path, **kwargs)
    -> list[{"dimension": str, "value": int, "detail": str}]
```

- `task` 来自 `envs/<env>/tasks/*.json`（探针清单或 manifest 顶层可指定 `task_id`；
  仅一个任务时可省略）。
- 样本被物化到隔离临时目录的 attempt 目录，满足 scorer 的
  `env_db.parent.name == attempt_id` 路径约定：
  - `<workspace_dir>/workspace/**` → 复制到 `<attempt>/skill_workspace/**`；
  - `envs/<env>/schema.sql` 会先在 `<attempt>/env.db` 上初始化空库；
  - `<workspace_dir>/env.sql` 会在该库上执行种子语句（适合 SQLite 业务态样本）；
  - 若直接提供 `<workspace_dir>/env.db`，则复制覆盖为 attempt 的 `env_db`。
- 总分按 `meta.yaml` 的 `dimensions[*].weight` 加权平均，缺失权重时等权，
  与 `backend/evaluator.py` 口径一致。
- `pass_threshold` 取 `meta.yaml` 顶层字段（缺省 60）；`score_total >= pass_threshold`
  视为该样本 passed。
- 维度判定失败：该维度 `value < pass_threshold`。

### 2.2 认证判定语义

- **单探针 `ok`**：
  - `expected_pass=true`：实际必须 `passed=true`；
  - `expected_pass=false`：实际必须 `passed=false`，且
    `expected_failed_dims` 必须是实际失败维度的子集（未命中即失败）。
  - scorer 抛异常、返回值非法、样本缺失等均记录到 `errors` 并判 `ok=false`。
- **维度 `probe_certified=true`**需同时满足：
  1. 至少一个 `expected_pass=true` 探针存在，且所有好探针未在该维度失败；
  2. 至少一个 `expected_pass=false` 探针声明该维度为 `expected_failed_dims`，
     且实际执行成功、确实命中该维度失败。
- **env 报告 `ok=true`**：所有探针 `ok`，且 `meta.yaml` 声明的所有维度均
  `probe_certified=true`。

---

## 3. 样本目录与 `manifest.yaml` 结构

标准布局：

```text
envs/<env>/
├── meta.yaml                  # 维度与 pass_threshold 声明（已有）
├── schema.sql                 # 可选：env DB 初始化脚本（已有）
├── tasks/<task>.json          # 任务定义（已有）
├── scorer.py                  # 正式 scorer（已有，只读调用）
└── probes/
    ├── manifest.yaml
    ├── good/                  # 已知好产物
    │   ├── workspace/...      # 放进 attempt/skill_workspace
    │   └── env.sql            # 可选：SQLite 业务态种子
    ├── bad_xxx/
    │   └── workspace/...
    └── bad_yyy/
        └── env.sql
```

`manifest.yaml` 示例：

```yaml
env: example-coding
task_id: sum_of_squares        # 可选：顶层默认任务
probes:
  - id: good_answer
    expected_pass: true
    expected_failed_dims: []
    workspace_dir: good        # 相对 probes 目录，不得越界
    description: "已知好产物：answer.txt 精确等于参考答案 385。"
  - id: wrong_answer
    expected_pass: false
    expected_failed_dims:
      - answer_correctness
    workspace_dir: bad_wrong_answer
    description: "已知坏产物：answer.txt 写了错误数字 386。"
  - id: missing_answer
    expected_pass: false
    expected_failed_dims:
      - answer_correctness
    workspace_dir: bad_missing_answer
    description: "已知坏产物：缺少 answer.txt，scorer 应判 0 分。"
```

字段约束（加载即校验，非法清单抛 `ProbeManifestError`）：

| 字段 | 类型 | 约束 |
|---|---|---|
| `id` | string | 必填、非空、同清单内唯一 |
| `expected_pass` | bool | 必填；`true` 时 `expected_failed_dims` 必须为空 |
| `expected_failed_dims` | list[string] | `expected_pass=false` 时非空；维度名对齐 `meta.yaml` |
| `workspace_dir` | string | 必填，相对 `probes/` 的已存在目录，禁止 `../` 越界 |
| `description` | string | 可选，说明该样本代表何种好/坏产物 |
| `task_id` | string | 可选，覆盖 manifest 顶层任务 |

内置两个自包含场景样板：

- `envs/example-coding`：`answer_correctness`
  - 好：`385`；坏：`386`；坏：缺失 `answer.txt`。
- `envs/example-tool-use`：`task_completion`
  - 好：3 条便签（milk / eggs / bread）；坏：2 条便签（value=66）；坏：空便签本（value=0）。

---

## 4. 报告 Schema 与 CLI 用法

### 4.1 JSON 报告 `octagon-probe-report-v1`

```json
{
  "schema_version": "octagon-probe-report-v1",
  "envs_path": "/abs/path/to/envs",
  "ok": true,
  "summary": {
    "envs": 2,
    "probes": 6,
    "probes_failed": 0,
    "dimensions": 2,
    "dimensions_certified": 2
  },
  "reports": [
    {
      "env_name": "example-coding",
      "env_dir": "...",
      "manifest_path": "...",
      "ok": true,
      "probes": [
        {
          "id": "good_answer",
          "description": "...",
          "expected_pass": true,
          "expected_failed_dims": [],
          "actual_passed": true,
          "score_total": 100,
          "pass_threshold": 100,
          "scores": [{"dimension": "answer_correctness", "value": 100, "detail": "..."}],
          "actual_failed_dims": [],
          "ok": true,
          "errors": []
        }
      ],
      "dimensions": {
        "answer_correctness": {
          "dimension": "answer_correctness",
          "probe_certified": true,
          "positive_probes": 1,
          "negative_probes": 2,
          "matched_negative_probes": 2,
          "detail": "已认证：1 个好探针通过，2 个坏探针命中失败"
        }
      }
    }
  ],
  "failures": []
}
```

Python 侧可直接消费：

```python
from backend.probes import verify_env_probes

report = verify_env_probes("envs/example-coding")
assert report.ok
assert report.dimensions["answer_correctness"].probe_certified
payload = report.to_dict()
```

### 4.2 CLI

```bash
# 校验 ./envs 下所有带 probes/manifest.yaml 的 env
python scripts/verify_probes.py --envs-path ./envs

# 只校验指定 env（可重复 --env）
python scripts/verify_probes.py --envs-path ./envs --env example-coding

# 可选：同时把 JSON 报告落盘
python scripts/verify_probes.py --envs-path ./envs --output probe-report.json
```

退出码与输出约定：

- `exit 0`：找到至少一个携带探针清单的 env，所有探针与全部维度认证通过；
- `exit 1`：任一探针/维度失败、某 env 执行异常或未发现任何探针清单；
- `stdout`：始终输出完整 JSON 报告，便于 CI 归档/机器消费；
- `stderr`：失败时逐条打印 `[env] probe <id>: <原因>` 与维度未认证原因。

CI 建议命令：

```bash
uv run pytest tests/test_probes.py -v
uv run python scripts/verify_probes.py --envs-path ./envs
```

---

## 5. 后续迁入 `octagon-release-gate` 的边界

当前放在 `open-agent-octagon` 只是过渡期样板，依据三契约拓扑，最终职责边界如下：

### 5.1 应迁入 `octagon-release-gate` / `open-octagon-evals`（裁决与门禁侧）

- Probe 认证执行器与报告生成（由 `backend/probes.py` 演进为门禁内核模块）；
- 探针清单校验、`probe_certified` 维度聚合与 JSON Schema 版本管理；
- 将认证结果注入 `octagon-verdict-v1` 的 `hard_gates[*].probe_certified`
  （例如在运行 `POST /v1/probes/verify` 或发版前预检时生成）；
- 发版门禁策略：仅允许 `probe_certified=true` 的 L1/L2 维度阻断发版；
  未认证维度只能降级为告警/影子模式，禁止直接误杀；
- CI 入口：对资产仓库中的每个 env 跑探针并发布 `octagon-probe-report-v1` 工件。

### 5.2 应留在资产库 `agent-octagon-representative-envs` / 当前 `envs/`

- env 本体：`meta.yaml`、`tasks/`、`schema.sql`、`core.py`、`scorer.py`；
- 版本化探针资产：`envs/<env>/probes/manifest.yaml` 与好/坏样本产物；
- 每个可进硬门禁的维度必须配套至少 1 好 + 1 坏探针，资产变更需同步更新探针。

### 5.3 应留在执行采集内核 `open-agent-octagon` / `-go`

- 只负责按 `RunSpec` 隔离运行并产出不可变 `EvidenceBundle`；
- **不参与打分、不参与裁决**；不再长期持有 Probe 认证框架；
- 迁移完成后可移除 `backend/probes.py` 与 `scripts/verify_probes.py`，改为在 CI
  中调用 `octagon-release-gate` 的认证入口/HTTP 接口。

### 5.4 迁移边界约束

- 探针框架只读 scorer，不得修改或回写权威分数与执行态；
- 报告结构升级须引入新的 `schema_version`（如 `octagon-probe-report-v2`），
  保持 `octagon-probe-report-v1` 向后兼容；
- 迁入门禁后仍需保持零 LLM / 零外网的确定性断言属性；
- 上层消费方只读机器报告与 `Verdict`，不得 import 内核内部模块。
