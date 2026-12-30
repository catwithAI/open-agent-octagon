.PHONY: sandbox-image sandbox-smoke archive-attempts archive-attempts-apply test-kernel test-services test-all

# agent 运行时镜像（spec: docs/specs/260909-agent-sandbox）。本地开发用；正式 tag 由 CI 发布。
SANDBOX_IMAGE ?= octagon-agent-runtime:dev

sandbox-image:
	docker/agent-runtime/build.sh $(SANDBOX_IMAGE)

sandbox-smoke:
	docker/agent-runtime/smoke.sh $(SANDBOX_IMAGE)

# attempt 归档（spec: docs/specs/260921-eval-storage-and-artifact-recovery）。
# 默认 dry-run：只打印将删什么、能回收多少。
DATA_PATH ?= ./data

archive-attempts:
	cd kernel && uv run python -m backend.tools.archive_attempts --data-path $(DATA_PATH)

archive-attempts-apply:
	cd kernel && uv run python -m backend.tools.archive_attempts --data-path $(DATA_PATH) --yes

test-kernel:
	cd kernel && uv run pytest -q
	cd kernel/web && npx tsc -b && npm test

test-services:
	cd contracts && uv run --with pytest pytest -q
	cd release-gate && uv run --with pytest pytest -q
	cd skill-studio && uv run --with pytest pytest -q
	cd app-audit && uv run --with pytest pytest -q
	cd app-audit/web && npx tsc -b && npm test
	cd evals && uv run --extra dev pytest -q

test-all: test-kernel test-services
