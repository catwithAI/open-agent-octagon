# OpenAgentOctagon 后端镜像。
#
# **边界：只装后端 API，不装 agent CLI，不含前端。**
#
# 各 agent CLI（claude / codex 等）是**被测对象**，不是后端的运行时依赖，
# 所以不进**本**镜像：本镜像解决的是后端进程的资源隔离与自动重启。
# 被测环境本身由另一个镜像定义——docker/agent-runtime/Dockerfile 把全部可测
# agent CLI 钉版本打进「agent 运行时镜像」，每个版本就是一个可锁定、可复现的
# 被测环境（spec: docs/specs/260909-agent-sandbox）。沙盒关闭时 CLI 仍走
# bind mount 从宿主机注入（见 docker-compose.yaml）。
# 注意：沙盒模式要求后端跑在宿主机（同路径挂载 + docker CLI），容器化后端
# 与沙盒模式当前不兼容，启动检查会报 sandbox_unavailable。
#
# 前端（web/）不在本镜像内：本镜像只提供 API（默认发行形态）。需要前端时在源码
# 侧 `npm run dev` 或单独部署静态资源。
#
# 场景目录（envs）也不打进镜像：通过 volume 挂载 + 配置 envs_path 注入（见 compose）。
#
# ---- 构建上下文是仓库根目录，不是 kernel/ ---------------------------------
# kernel/pyproject.toml 用相对路径声明共享契约包：
#
#   [tool.uv.sources]
#   octagon-contracts = { path = "../contracts", editable = true }
#
# 相对路径只有在镜像里保持仓库中的兄弟目录关系才解析得通，所以构建上下文
# 必须是仓库根目录，并在镜像内还原 `kernel/` + `contracts/` 布局：
#
#   docker build -f kernel/Dockerfile -t open-agent-octagon:latest .
#   cd kernel && docker compose up -d --build   # compose 里 context: ..（见 compose 文件）
#
# 构建上下文瘦身与防凭据泄漏清单见 kernel/Dockerfile.dockerignore
# （BuildKit 按 `<Dockerfile 文件名>.dockerignore` 匹配）。

FROM python:3.12-slim AS base

# uv：与本地开发同一套依赖解析，避免「本地能跑、镜像里版本不同」。
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1

# 运行时系统依赖：
# - git：部分 env / agent 工作区需要；
# - curl：容器健康检查用；
# - libreoffice-impress + poppler-utils + fonts-noto-cjk：PPTX 高保真渲染预览。
RUN apt-get update && apt-get install --no-install-recommends -y \
        git curl libreoffice-impress poppler-utils fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# ---- 依赖层：先只拷依赖清单，改代码不必重装依赖 ----------------------------
# 目录布局与仓库一致（/app/kernel 与 /app/contracts 是兄弟目录），
# 这样 pyproject.toml 里的 `path = "../contracts"` 在镜像内指向同一份契约源码，
# uv.lock 里 `source = { editable = "../contracts" }` 不需要任何改写。
#
# contracts/ 拷整个目录：uv 按 editable 方式安装 octagon-contracts，
# 构建可编辑 wheel 需要 pyproject.toml + README.md + octagon_contracts/ 包源码。
COPY contracts/ ./contracts/
# README.md 是 kernel/pyproject.toml 的 `readme` 字段，hatchling 装项目本体时必须存在。
COPY kernel/pyproject.toml kernel/uv.lock kernel/README.md ./kernel/
# 只装依赖、不装项目本身（项目代码在下一层拷进来），最大化缓存命中。
# --project kernel：venv 落在 /app/kernel/.venv，与本地开发目录结构一致。
RUN uv sync --project kernel --frozen --no-install-project --no-dev

# ---- 代码层 ---------------------------------------------------------------
COPY kernel/backend/ ./kernel/backend/
COPY kernel/octagon/ ./kernel/octagon/
RUN uv sync --project kernel --frozen --no-dev

# 运行时工作目录是 /app（不是 /app/kernel）：配置文件名 `octagon.yaml` 与
# 默认 data_path `./data` 都相对 cwd 解析，compose 正是把这两者挂到 /app 下。
ENV PATH="/app/kernel/.venv/bin:$PATH"

# 非 root 运行。UID/GID 1000 与常见宿主机首个用户对齐，使 bind mount 进来的
# data/ 与 agent CLI 目录权限可用；按需在 compose 里覆盖。
RUN groupadd -g 1000 octagon 2>/dev/null || true \
    && useradd -u 1000 -g 1000 -m -s /bin/bash octagon 2>/dev/null || true \
    && mkdir -p /app/data && chown -R 1000:1000 /app
USER 1000:1000

EXPOSE 8100

HEALTHCHECK --interval=30s --timeout=10s --start-period=40s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8100/api/healthz || exit 1

CMD ["python", "-m", "uvicorn", "backend.main:create_app", "--factory", \
     "--host", "0.0.0.0", "--port", "8100"]
