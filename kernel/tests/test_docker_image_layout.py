"""守护 kernel 容器镜像的构建布局。

`kernel/pyproject.toml` 用相对路径声明共享契约包：

    [tool.uv.sources]
    octagon-contracts = { path = "../contracts", editable = true }

PyPI 上**没有** `octagon-contracts`，所以 docker 构建上下文必须是仓库根，
且镜像内要保持 `kernel/` 与 `contracts/` 的兄弟目录关系（`/app/kernel` +
`/app/contracts`）。任一条件被改回去，`docker build` 都会在 uv 解析依赖时失败；
CI 的 `docker-image-deps` job 会用同一布局真跑一遍 `uv sync`。
"""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCKERFILE = REPO_ROOT / "kernel" / "Dockerfile"
COMPOSE = REPO_ROOT / "kernel" / "docker-compose.yaml"

DEP_SYNC = "uv sync --project kernel --frozen --no-install-project --no-dev"
FULL_SYNC = "uv sync --project kernel --frozen --no-dev"
COPY_BACKEND = "COPY kernel/backend/ ./kernel/backend/"
COPY_OCTAGON = "COPY kernel/octagon/ ./kernel/octagon/"


def _instructions(path: Path) -> str:
    """返回去掉注释/空行、合并续行后的 Dockerfile 指令文本。"""
    lines: list[str] = []
    buf = ""
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.endswith("\\"):
            buf += line[:-1] + " "
            continue
        lines.append((buf + line).strip())
        buf = ""
    if buf:
        lines.append(buf.strip())
    return "\n".join(lines)


def test_dockerfile_copies_contracts_and_kernel_project_sources() -> None:
    text = _instructions(DOCKERFILE)
    # 兄弟目录布局：contracts/ 整体拷进来，editable 安装才能构建出契约包 wheel。
    assert "COPY contracts/ ./contracts/" in text
    # kernel 项目元数据 + readme（hatchling 装项目本体需要 readme 文件存在）。
    assert "kernel/pyproject.toml" in text
    assert "kernel/uv.lock" in text
    assert "kernel/README.md" in text
    assert COPY_BACKEND in text
    assert COPY_OCTAGON in text


def test_dockerfile_keeps_dependency_layer_before_code_layer() -> None:
    """依赖层先装、代码层后装：改业务代码不该触发全量重装依赖。"""
    text = _instructions(DOCKERFILE)
    assert DEP_SYNC in text
    assert FULL_SYNC in text
    assert text.index(DEP_SYNC) < text.index(COPY_BACKEND)
    assert text.index(COPY_BACKEND) < text.index(FULL_SYNC)


def test_compose_builds_from_repo_root() -> None:
    text = COMPOSE.read_text(encoding="utf-8")
    assert "context: .." in text, "构建上下文必须是仓库根（contracts/ 与 kernel/ 可见）"
    assert "dockerfile: kernel/Dockerfile" in text


def test_compose_runtime_paths_match_image_layout() -> None:
    text = COMPOSE.read_text(encoding="utf-8")
    # venv 在 /app/kernel/.venv；运行时 cwd 仍是 /app，配置与数据挂在 /app 下。
    assert "PATH=/app/kernel/.venv/bin:" in text
    assert "./data:/app/data" in text
    assert "./octagon.yaml:/app/octagon.yaml:ro" in text


def test_dockerignore_is_scoped_to_the_dockerfile() -> None:
    """上下文变成仓库根后 kernel/.dockerignore 失效，改用 Dockerfile 同名清单。"""
    scoped = REPO_ROOT / "kernel" / "Dockerfile.dockerignore"
    assert scoped.is_file(), "缺少 kernel/Dockerfile.dockerignore"
    assert not (REPO_ROOT / "kernel" / ".dockerignore").exists(), (
        "kernel/.dockerignore 在仓库根上下文下不生效，会让人误以为凭据已被排除"
    )
    text = scoped.read_text(encoding="utf-8")
    assert "kernel/octagon.yaml" in text, "凭据文件必须排除在构建上下文之外"
    assert "**/.venv/" in text