# octagon-release-gate

面向 CI/CD、Blade Agent 发版与软件工厂的独立发布门禁 CLI，消费只读 `octagon-verdict-v1` 契约：

- **红黄灯分层退出码**：`pass → 0`、`warn → 0`（输出黄灯告警）、`block → 2`（阻断）、`infra_error → 3`（提示重试，不误杀为能力失败）；
- **影子模式**：`--mode shadow` 只把判决写入 SQLite/JSONL 账本，永远返回 `0`；
- **带审计的例外放行**：`--override-by` / `--override-reason` / `--override-expires` 校验必填理由与未过期时间，写入审计账本后放行返回 `0`；
- **账本统计**：`octagon-gate stats` 汇总总次数、`pass/warn/block/infra_error` 分布与 override 统计；
- **零主仓源码依赖**：不 import 主仓 `kernel/` 任何实现，只消费仓库内共享包 `octagon-contracts`（v1 三契约的唯一定义）+ `httpx` + `pydantic`，可独立安装运行。

## 定位与边界

- **承接拆分来源**：将“发布门禁规则（红/黄灯分层、影子模式统计、Override 审计）”“Probe 探针 CI 校验”与“Handoff Tax 验收流”独立出 Octagon 核心仓；
- **底层依赖**：仅消费 Octagon 内核的 `RunSpec` 与只读 `Verdict` API（不 import 主仓源码）；
- **相关文档**：详见 [`docs/release-gate/`](../docs/release-gate/README.md)（[Probe 探针与门禁规范](../docs/release-gate/extracted-probes-and-gate.md) ｜ [Verdict HTTP 契约消费指南](../docs/contracts/verdict-api-contract.md)）。

## 快速上手

`octagon-contracts` 是本仓库 `/contracts` 下的**本地工作区包**（`pyproject.toml`
里 `[tool.uv.sources] octagon-contracts = { path = "../contracts" }`），**不在 PyPI 上**。
因此必须用 `uv` 在 `release-gate/` 目录内安装（uv 会按路径依赖解析契约包）：

```bash
cd release-gate
uv sync --extra dev        # 安装依赖 + 本包，并生成 .venv

# 之后任选一种入口：
uv run octagon-gate --help # 推荐：直接跑项目内 venv 的 CLI
uv run python -m release_gate.cli --help
```

> ⚠️ **不要用裸 `pip install .` / `pip install -e .`**：pip 不认识
> `[tool.uv.sources]`，会去 PyPI 找 `octagon-contracts`（不存在 → 安装失败；
> 一旦有人抢注同名包还会造成依赖混淆）。若必须用 pip 生态，请把本地契约包一并
> 显式安装：`pip install -e ../contracts -e .`（或 `uv pip install -e ../contracts -e .`）。

CLI 命令名是 `octagon-gate`（`release-gate` 作为兼容别名保留，二者等价）。

### 1. 从本地 `verdict.json` 执行门禁

```bash
uv run octagon-gate check \
  --verdict-file ./verdict.json \
  --ledger-db ./.release-gate/ledger.sqlite3 \
  --ledger-jsonl ./.release-gate/ledger.jsonl

echo "exit=$?"
```

### 2. 从 Octagon HTTP API 读取判决

```bash
uv run octagon-gate check \
  --base-url "${OCTAGON_BASE_URL:-http://127.0.0.1:8100}" \
  --attempt-id att_20261218_001 \
  --baseline-attempt-id att_20261217_000 \
  --ledger-db ./.release-gate/ledger.sqlite3 \
  --ledger-jsonl ./.release-gate/ledger.jsonl
```

请求路径：`GET /api/v1/attempts/{attempt_id}/verdict`（可选 `?baseline_attempt_id=...`），载荷按 `octagon-verdict-v1` 严格校验（拒绝未知字段、错误或缺失的 `schema_version`）。

### 3. 影子模式（Phase A 接入）

```bash
uv run octagon-gate check \
  --base-url "$OCTAGON_BASE_URL" \
  --attempt-id "$ATTEMPT_ID" \
  --mode shadow \
  --ledger-db ./.release-gate/ledger.sqlite3 \
  --ledger-jsonl ./.release-gate/ledger.jsonl
# 无论判决为 pass / warn / block / infra_error，均返回 exit 0
```

### 4. 审计例外放行（Override）

```bash
uv run octagon-gate check \
  --verdict-file ./verdict.json \
  --override-by alice \
  --override-reason "Incident #42 hotfix approved by release manager" \
  --override-expires "2026-12-20T00:00:00Z" \
  --ledger-db ./.release-gate/ledger.sqlite3 \
  --ledger-jsonl ./.release-gate/ledger.jsonl
# 校验通过后放行返回 exit 0，并在 SQLite/JSONL 账本中记录审计字段
```

规则：

- 三个 override 参数必须同时提供，且 `--override-by`、`--override-reason` 非空；
- `--override-expires` 支持 ISO-8601 时间戳（`Z`、`+08:00` 或 naive 按 UTC）与日期（`YYYY-MM-DD` 视为当日 UTC 23:59:59.999999 前有效）；
- 过期、非法或缺失参数的 override 在 enforce 模式下 fail-closed 返回 `2`，且不写账本；shadow 模式下忽略非法 override 并仍返回 `0`。

### 5. 查看账本统计

```bash
uv run octagon-gate stats \
  --ledger-db ./.release-gate/ledger.sqlite3 \
  --ledger-jsonl ./.release-gate/ledger.jsonl

# 机器可读 JSON
uv run octagon-gate stats --ledger-db ./.release-gate/ledger.sqlite3 --json
```

输出示例：

```text
Release Gate Ledger Stats
Total checks: 5
Decisions:
  pass:        1
  warn:        1
  block:       3
  infra_error: 0
Overrides:
  applied:  1
  provided: 1
  rate:     20.00%
  by_actor:
    alice: 1
  by_decision:
    block: 1
Modes:
  enforce: 4
  shadow: 1
```

`stats` 优先读取 SQLite 账本；当 SQLite 不存在或无记录时回退读取 JSONL 账本。

## 退出码约定

| 判决 / 情形 | enforce 退出码 | shadow 退出码 | 含义 |
|---|---|---|---|
| `pass` | `0` | `0` | 放行 |
| `warn` | `0` | `0` | 放行但输出黄灯告警与 `soft_findings`，需知晓确认 |
| `block` | `2` | `0` | 阻断发版，输出失败硬门禁与 `requested_changes` |
| `infra_error` | `3` | `0` | 基础设施/上游/契约读取故障，应重试，不计能力失败 |
| 合法 override 放行 | `0` | `0` | 记录审计账本后放行 |
| 非法/过期 override、参数错误 | `2` | `0` | fail-closed（shadow 忽略无效 override） |

补充：`octagon-verdict-v1` 载荷被防御性复核——任一 `probe_certified=true` 的失败硬门禁或 L3 `soft_findings` 不会被降级为 `pass`；`infra_error` 始终最高优先级。

## 账本结构

每次 `check`（含失败读取）都会同时写入：

- **SQLite**：表 `gate_checks`，字段包括 `recorded_at`、`verdict_id`、`attempt_id`、`decision`、`decision_reason`、`mode`、`verdict_exit_code`、`effective_exit_code`、`overridden`、`override_by`、`override_reason`、`override_expires`、`error`、`verdict_json`；
- **JSONL**：每条记录一行，包含完整判决 JSON 与审计字段，便于归档和外部统计。

## GitHub Actions CI 接入示例

`octagon-contracts` 是本地工作区包，**没有**发布到 PyPI，所以 CI 里不能 `pip install .`：
必须 checkout 整个 monorepo（`contracts/` 与 `release-gate/` 的相对布局是路径依赖的前提），
再用 `uv` 安装。

```yaml
name: release-gate

on:
  workflow_dispatch:
    inputs:
      attempt_id:
        description: Octagon attempt id
        required: true
  pull_request:

jobs:
  gate:
    runs-on: ubuntu-latest
    env:
      OCTAGON_BASE_URL: ${{ vars.OCTAGON_BASE_URL }}
      ATTEMPT_ID: ${{ github.event.inputs.attempt_id || 'att_20261218_001' }}
      LEDGER_DIR: .release-gate
    defaults:
      run:
        working-directory: release-gate
    steps:
      - uses: actions/checkout@v4

      # 只需要 uv：它认识 [tool.uv.sources] 里的 ../contracts 路径依赖。
      - uses: astral-sh/setup-uv@v5
        with:
          enable-cache: true

      - name: Set up Python 3.12
        run: uv python install 3.12

      - name: Install release-gate
        run: uv sync --extra dev

      - name: Run release gate (enforce)
        id: gate
        continue-on-error: true
        run: |
          mkdir -p "$LEDGER_DIR"
          set +e
          uv run octagon-gate check \
            --base-url "$OCTAGON_BASE_URL" \
            --attempt-id "$ATTEMPT_ID" \
            --ledger-db "$LEDGER_DIR/ledger.sqlite3" \
            --ledger-jsonl "$LEDGER_DIR/ledger.jsonl"
          code=$?
          echo "exit_code=$code" >> "$GITHUB_OUTPUT"
          set -e
          case "$code" in
            0) echo "Release gate passed or warned (non-blocking)." ;;
            3) echo "::warning title=Release Gate::infra_error (retryable, not an agent failure). Retry this workflow." ;;
            2) echo "::error title=Release Gate::block — release rejected. See gate output / requested_changes." ;;
            *) echo "::error title=Release Gate::unexpected exit code $code" ;;
          esac
          exit "$code"

      - name: Gate stats
        if: always()
        run: |
          if [ -f "$LEDGER_DIR/ledger.sqlite3" ]; then
            uv run octagon-gate stats --ledger-db "$LEDGER_DIR/ledger.sqlite3" --ledger-jsonl "$LEDGER_DIR/ledger.jsonl"
          fi

      - name: Upload gate ledger
        if: always()
        uses: actions/upload-artifact@v4
        with:
          name: release-gate-ledger
          path: release-gate/.release-gate/
          if-no-files-found: ignore
```

影子模式试点只需在 `check` 命令加上 `--mode shadow`；该步骤将始终以 `0` 结束，统计信息仍会完整写入账本供 `uv run octagon-gate stats` 分析。

## 本地开发与测试

```bash
cd release-gate
uv sync --extra dev
uv run octagon-gate --help      # 冒烟：CLI 入口可用
uv run pytest -q
```

## 目录结构

```text
.
├── pyproject.toml
├── README.md
├── release_gate/
│   ├── __init__.py
│   ├── gate.py      # octagon-verdict-v1 模型、HTTP/本地读取、分层决策、override 校验
│   ├── ledger.py    # SQLite + JSONL 账本与 stats 聚合
│   └── cli.py       # octagon-gate check / stats 入口与退出码
└── tests/
    └── test_gate.py
```

详细规范文档见 [`docs/release-gate/`](../docs/release-gate/README.md) 与 [`docs/contracts/`](../docs/contracts/README.md)。
