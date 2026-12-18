# OpenAgentOctagon Go

Go 重构工作区。当前阶段提供资源受控的 API 基础壳、bounded admission 和流式事件 segment reader/writer。

```bash
go test ./...
go run ./cmd/octagon-api
curl -s localhost:8100/api/healthz
```

本项目只做代码重构；线上启停、生产切换和 data/SQLite 迁移按 `docs/specs/260929-go-rewrite/tasks.md` 的范围说明另行处理。

## Current Go migration status

The current implementation includes the SQLite-compatible read path, bounded event
segments, admission control, process lifecycle control, JSON-RPC transport, Python
scorer bridge, and the locked dsh SDK JSON-RPC client. The dsh compatibility lock is
in `compat/dsh/runtime.lock`; it intentionally targets `deepseek-harness-sdk==0.1.0rc6`
until a newer runtime is verified against the protocol corpus. No database migration
or production service operation is performed by this repository yet.
