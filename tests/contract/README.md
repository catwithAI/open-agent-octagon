# Octagon v1 HTTP 契约一致性测试

`test_v1_conformance.py` 是语言无关的 HTTP 契约套件，用 `backend/contracts.py` 的
Pydantic 模型严格校验：

- `GET /api/v1/attempts/{attempt_id}/evidence` → `octagon-evidence-bundle-v1`
- `GET /api/v1/attempts/{attempt_id}/verdict` → `octagon-verdict-v1`

校验范围包括：模型字段与枚举（`extra="forbid"`）、`schema_version`、`attempt_id`
一致性、404 语义、重复只读调用幂等性，以及 `infra_error` 不得被误判为 `block`。

## 默认模式（本地 Python FastAPI `TestClient`）

未设置 `OCTAGON_CONTRACT_BASE_URL` 时，测试自动在临时目录初始化 SQLite 与 artifact，
准备覆盖 `pass` / `warn` / `block` / `infra_error` 四态的测试 attempt，并启动本地
FastAPI `TestClient` 验证接口，同时确认只读查询不会改写 SQLite 文件。

```bash
/Users/thoma/self_codes/open-agent-octagon/.venv/bin/pytest tests/contract/test_v1_conformance.py -v
```

## 外部服务模式（如 `open-agent-octagon-go`）

设置 `OCTAGON_CONTRACT_BASE_URL` 后，测试通过 `httpx` 直接请求外部服务：

1. 用合法 `RunSpec`（`agent="fake"`）调用 `POST /api/v1/runs` 获取 `attempt_id`；
2. 等待该 attempt 的 evidence / verdict 可读（默认最多 60 秒）；
3. 用同一套 Pydantic 契约与语义检查校验返回 JSON、404 语义和重复调用幂等性。

```bash
OCTAGON_CONTRACT_BASE_URL=http://127.0.0.1:8100 \
  /Users/thoma/self_codes/open-agent-octagon/.venv/bin/pytest tests/contract/test_v1_conformance.py -v
```

默认提交的 `RunSpec` 使用 `env_ref.name=example-coding`、`task_ids=["sum_of_squares"]`，
可通过以下环境变量覆盖：

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `OCTAGON_CONTRACT_BASE_URL` | 空（本地模式） | 外部服务根地址 |
| `OCTAGON_CONTRACT_ENV_NAME` | `example-coding` | `RunSpec.env_ref.name` |
| `OCTAGON_CONTRACT_ENV_VERSION` | `v1` | `RunSpec.env_ref.version` |
| `OCTAGON_CONTRACT_TASK_ID` | `sum_of_squares` | `RunSpec.env_ref.task_ids[0]` |
| `OCTAGON_CONTRACT_HTTP_TIMEOUT_SECONDS` | `30` | 单次 HTTP 请求超时 |
| `OCTAGON_CONTRACT_RUN_TIMEOUT_SECONDS` | `60` | 等待 attempt 就绪的超时 |

本测试只新增契约测试与说明文件，不修改任何主业务逻辑代码。
