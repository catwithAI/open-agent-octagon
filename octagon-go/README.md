# OpenAgentOctagon Go (`octagon-go/`)

Go 轻量执行面参考实现，与 `kernel/` 共同遵守 `RunSpec / EvidenceBundle / Verdict` v1 HTTP 契约，提供资源受控的 API 基础壳、bounded admission 和流式事件 segment reader/writer。

```bash
cd octagon-go
go test ./...
go run ./cmd/octagon-api
curl -s localhost:8100/api/healthz
```

验证跨语言 v1 契约一致性（在另一终端运行）：

```bash
cd kernel
OCTAGON_CONTRACT_BASE_URL=http://127.0.0.1:8100 \
  uv run pytest tests/contract/test_v1_conformance.py -v
```

详见 [Monorepo 总览](../README.md) 与 [v1 契约一致性测试说明](../kernel/tests/contract/README.md)。

## Current Go migration status

The current implementation includes the SQLite-compatible read path, bounded event
segments, admission control, process lifecycle control, JSON-RPC transport, Python
scorer bridge, and the locked dsh SDK JSON-RPC client. The dsh compatibility lock is
in `compat/dsh/runtime.lock`; it intentionally targets `deepseek-harness-sdk==0.1.0rc6`
until a newer runtime is verified against the protocol corpus. No database migration
or production service operation is performed by this repository yet.
