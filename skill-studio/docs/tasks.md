# Skill Studio 实施任务清单（`tasks.md`）

> **设计依据**：[`docs/design.md`](design.md)  
> **交互原型**：[`docs/reports/261221-skill-studio-concept.html`](../../docs/reports/261221-skill-studio-concept.html)  
> **目标**：打通 `skill-studio/` ↔ `kernel/` 完整闭环，聚焦 **提升 Skill 能力** 与 **保证多模型执行稳定性**，严格保持两服务零源码耦合（仅通过 HTTP 契约交互）。

---

## 依赖拓扑与并行建议

```text
  T1 (kernel/ 挂载 RunSpec.assets) ─────────────────────────┐
                                                            ├──► T6 (双服务端到端联调 & CI)
  T2 (studio 后端: 异步多模型矩阵 + 快照链 + 复测) ──┬──► T4 (studio 后端: L1 确定性归因)
                                                    ├──► T5 (studio/web: 极简 3 页前端) ──┘
                                                    └──► T7 (Phase 2: L2 AI 诊断 & Diff 生成)
  T3 (studio 后端: Kernel 目录代理 & 终态轮询) ──────┘
```

- **第一批可并行**：`T1`（`kernel/`）、`T2` + `T3`（`skill-studio/skill_studio/`）
- **第二批可并行**：`T4`（L1 归因模块）、`T5`（`skill-studio/web/` 前端）
- **第三批收口**：`T6`（双服务真实联调 + 全量测试 + PR）
- **阶段 2 扩展**：`T7`（L2 LLM 深度诊断与 `SKILL.md` Patch Diff 生成）

---

## Phase 1：核心闭环（能力提升 + 多模型稳定性验证）

### T1：`kernel/` 侧支持解析并动态挂载 `RunSpec.assets`
- **范围**：`kernel/backend/`、`kernel/tests/`
- **目标**：让 `POST /api/v1/runs` 传入的 `assets[]`（不可变 Skill 快照）真正挂载进 Agent 会话，且保持对 `skill-studio/` 零源码 import。
- **子项**：
  - [x] **T1.1 新增 `kernel/backend/asset_resolver.py`**：
    - 读取环境变量 `SKILL_STUDIO_BASE_URL`（可选配置）；
    - 当 `AssetRef.source == "skill-studio"`（或配置了 `SKILL_STUDIO_BASE_URL`）时，调用 `GET {base}/v1/snapshots/{snapshot_hash}` 拉取 `content.files`；
    - 校验路径安全（禁止绝对路径与 `..` 穿越）并对规范化快照内容二次校验 SHA-256；
    - 将解析结果落盘至 `attempt_dir / "mounted_assets.json"` 供审计与溯源。
  - [x] **T1.2 透传 `spec.assets` 至执行链路**：
    - `kernel/backend/v1_runs.py::_create_real_run` 将 `spec.assets` 传入 `NormalizedRunRequest` / `DispatchJob`；
    - `fake` Agent 同样落盘 `mounted_assets.json`，便于本地无 BA 凭证时跑契约测试。
  - [x] **T1.3 `blade-agent` 动态挂载 Skill**：
    - 在 `kernel/backend/adapters/blade_service.py` 创建隔离会话（`memory_enabled=False`）后，若存在解析后的 Skill 文件，调用 `client.upload_session_skill(session_id, name=f"studio/{asset_id}", files=files)`，并在 `chat()` 中附带 `refs=[{"provider": "skill", "id": name, "label": name}]`；
    - `assets=[]` 时保持原有纯净行为，不上传也不加 `refs`。
  - [x] **T1.4 单元测试与契约测试**：
    - 新增 `kernel/tests/test_v1_asset_mount.py`：覆盖快照拉取、SHA-256 校验失败拒绝、路径穿越拦截、`fake` Agent 落盘、`blade_service` mock `upload_session_skill` + `refs` 透传。
- **验收命令**：
  ```bash
  cd kernel && uv run pytest tests/test_v1_asset_mount.py tests/contract/ -v
  ```

---

### T2：`skill-studio/` 后端 — 快照演进链、ZIP 导入与 Diff
- **范围**：`skill-studio/skill_studio/db.py`、`skill-studio/skill_studio/app.py`、`skill-studio/tests/`
- **目标**：支持 `v1 → v2 → v3` 版本演进管理、编辑保存与快速对比，保持历史快照绝对不可变。
- **子项**：
  - [x] **T2.1 快照血缘与备注字段**：
    - `db.py` 兼容迁移 `snapshots` / `asset_snapshots`，增加可选 `parent_snapshot_hash` 与 `note`（修改说明），不破坏现有不可变触发器与已有表数据；
    - `POST /v1/assets/{asset_pk}/snapshots` 支持传入 `parent_snapshot_hash` 与 `note`。
  - [x] **T2.2 ZIP 包导入接口**：
    - 新增 `POST /v1/assets/{asset_pk}/import-zip`（或新建资产导入），安全解压 ZIP（防 ZIP 炸弹与路径穿越）、校验包含 `SKILL.md`，生成不可变快照并返回 `snapshot_hash`。
  - [x] **T2.3 快照逐文件 Unified Diff**：
    - 新增 `GET /v1/snapshots/diff?left={hash1}&right={hash2}`，按文件路径对比增/删/改，返回文本 Unified Diff 及变更统计。
  - [x] **T2.4 版本演进概览接口**：
    - `GET /v1/assets/{asset_pk}` 返回每个快照对应的最新评测稳定性摘要（总通过率、各模型通过率、均分），供工作台直接渲染版本演进表。
- **验收命令**：
  ```bash
  cd skill-studio && uv run pytest tests/test_studio.py -v
  ```

---

### T3：`skill-studio/` 后端 — 异步多模型稳定性压测、终态轮询与两段式复测
- **范围**：`skill-studio/skill_studio/octagon_client.py`、`skill-studio/skill_studio/app.py`、`skill-studio/skill_studio/passport.py`、`skill-studio/tests/`
- **目标**：将压测从「同步阻塞 + 强制无 Skill A/B」升级为「异步多模型 × 多次重复稳定性压测」，真正适配真实 `kernel/`（1~5 分钟执行周期）。
- **子项**：
  - [x] **T3.1 `OctagonClient` 终态轮询与目录发现**：
    - 升级 `collect_attempt`：识别 `EvidenceBundle.execution_status`，在处于 `queued / running / pending / scoring` 等非终态时持续轮询，直到进入终态后再拉取最终 `Verdict`；
    - 新增 `list_envs()`、`list_models()` 方法对接 `kernel/` 的 `GET /api/envs` 与 `GET /api/models`；
    - 在 `app.py` 暴露代理接口 `GET /v1/kernel/envs` 与 `GET /v1/kernel/models`，以及返回 `kernel_web_base_url` 供前端拼接外链。
  - [x] **T3.2 评测模式升级（默认多模型稳定性模式，兼容旧 A/B 模式）**：
    - `POST /v1/benchmarks` 新增 `mode: Literal["stability", "ab"] = "stability"` 与 `async_mode: bool = True`：
      - `stability` 模式（默认）：只跑挂载当前快照的实验组（每个 `agent × model × repeats` 独立会话执行），不白跑无 Skill 对照组；
      - `ab` 模式：保留兼容现有成对对照测试逻辑；
      - `async_mode=True` 时立即返回 `202 Accepted`（含 `benchmark_id`、`status="running"`），后台线程池并发提交与轮询，实时落盘进度（每个 `model × repeat` 的 `run_id / attempt_id / status`）；
      - 保留 `async_mode=False` 兼容同步单测。
  - [x] **T3.3 两段式复测接口**：
    - 新增 `POST /v1/benchmarks/{benchmark_id}/retest`：
      - 入参：`snapshot_hash`（新快照）、`scope: Literal["failed_only", "all"] = "failed_only"`、`repeats: int | None`；
      - `failed_only` 仅筛选上次 benchmark 中存在失败（非 `pass`）的模型目标快速复测；`all` 复测全部模型矩阵以验证强模型零回归；
      - 记录 `parent_benchmark_id` 关联上一轮评测，用于纵向对比。
  - [x] **T3.4 `passport.py` 适配 `stability` 模式**：
    - 在无对照组时正常生成 `SkillPassport`：输出 `compatibility_matrix`（`full / partial / none / unknown`）、逐模型通过率（如 `3/3` / `2/3`）、`minimum_stable_model`（最低稳定可用模型）与 `known_failure_boundaries`；
    - 严格保持 `infra_error` 剔除出能力统计、`settling` 成本不写假数。
- **验收命令**：
  ```bash
  cd skill-studio && uv run pytest tests/test_studio.py -v
  ```

---

### T4：`skill-studio/` 后端 — L1 确定性归因引擎
- **范围**：`skill-studio/skill_studio/diagnosis.py`（新增）、`skill-studio/skill_studio/app.py`、`skill-studio/tests/test_diagnosis.py`（新增）
- **目标**：零模型成本，基于 `EvidenceBundle + Verdict + ATIF` 自动产出结构化失败归因与版本纵向对比。
- **子项**：
  - [x] **T4.1 新增 `skill_studio/diagnosis.py`**：
    - **稳定性矩阵聚合**：按 `(agent, model)` 聚合通过次数/总次数、均分、平均耗时/成本、每次执行的 `run_id / attempt_id / decision`；
    - **故障分层标签**：自动标注 `weak_model_only`（强模型全过、弱模型失败）vs `common_failure`（全模型共性失败）；
    - **脚本合规性审计**：从快照文件树提取 `scripts/*` 文件名，若可获取 ATIF 摘要/轨迹，核对每次执行是否调用对应脚本及是否报错；
    - **根因初判与建议汇总**：聚合 `hard_gates` 失败频次、`soft_findings` 与 `requested_changes`，映射到标准根因分类（`instruction_drift | script_bug | prompt_overload | trigger_miss`），并附上 `attempt_id` 证据锚点；
    - **版本纵向对比（`v(n-1) → v(n)`）**：当存在 `parent_benchmark_id` 或同资产上一版同场景评测时，自动计算每个模型的通过率变化与强模型回归告警。
  - [x] **T4.2 暴露诊断接口**：
    - 新增 `GET /v1/benchmarks/{benchmark_id}/diagnosis`。
  - [x] **T4.3 单元测试 + AST 边界测试**：
    - 新增 `tests/test_diagnosis.py` 覆盖弱模型偶发失败、全模型共性失败、`infra_error` 剔除、版本对比与回归检测；确保 `test_studio.py` 的 AST 零耦合守护测试依然通过。
- **验收命令**：
  ```bash
  cd skill-studio && uv run pytest tests/ -v
  ```

---

### T5：`skill-studio/web/` — 极简 3 页中文 Web 工作台
- **范围**：`skill-studio/web/`（新增 React + Vite + TypeScript + Tailwind 项目，沿用 `kernel/web` 视觉规范与深浅色主题）
- **目标**：严格按 [`261221-skill-studio-concept.html`](../../docs/reports/261221-skill-studio-concept.html) 实现 3 个核心页面，不重造轨迹/产物预览轮子。
- **子项**：
  - [x] **T5.1 项目脚手架与基础框架**：
    - Vite + React + TypeScript + Tailwind + Vitest；顶部导航、深浅色主题切换、API Client（代理 `/v1`）。
  - [x] **T5.2 页面 1：工作台（`/`）**：
    - 左侧 Skill 列表（带稳定性徽章、导入 ZIP / 新建 Skill 弹窗）；
    - 右侧版本演进总览表（`v1 → v2` 在各模型上的通过率对比）+ 「发起多模型稳定性评测」面板（从 `/v1/kernel/envs` 与 `/v1/kernel/models` 动态拉取选项，支持多选模型与 `repeats=1/3/5`）。
  - [x] **T5.3 页面 2：稳定性矩阵与诊断页（`/benchmarks/:id`）**：
    - 运行中自动轮询进度；
    - 总体稳定性 KPI 卡 + 多模型稳定性矩阵表（每个圆点标示单次通过/失败，点击一键新标签页打开 `{kernel_web_base_url}/runs/{run_id}`）；
    - L1 失败归因与优化建议清单 + 兼容性与稳定性证书（`SkillPassport`）卡片（支持一键生成、展开 JSON、复制）。
  - [x] **T5.4 页面 3：改写与复测页（`/assets/:id/edit`）**：
    - 左栏文件树 + `SKILL.md`/脚本编辑器（支持切换相对上一版的 Unified Diff 视图）；
    - 右栏常驻上次评测的失败归因与待解决问题；
    - 底部双按钮：「保存为新快照 · 仅复测失败模型」与「保存为新快照 · 全矩阵复测」。
  - [x] **T5.5 静态托管与前端测试**：
    - `skill-studio/app.py` 支持通过环境变量 `SKILL_STUDIO_WEB_DIST` 静态托管构建后的前端（SPA fallback），单进程即可同时提供 API 与页面；
    - 编写 Vitest 组件测试覆盖 3 个核心视图的关键渲染与交互。
- **验收命令**：
  ```bash
  cd skill-studio/web && npx tsc -b && npm test && npm run build
  ```

---

### T6：双服务端到端联调与 CI 接入
- **范围**：`skill-studio/`、`kernel/`、`.github/workflows/`
- **目标**：验证完整本地双服务闭环并接入 Monorepo CI。
- **子项**：
  - [x] **T6.1 双服务端到端测试**：
    - 同时拉起 `skill-studio`（`:8090`）与 `kernel`（`:8100`，`SKILL_STUDIO_BASE_URL=http://127.0.0.1:8090`），用 `fake` Agent 跑通：创建 Skill → 注册 `v1` 快照 → 发起多模型 × `repeats=3` 评测 → 校验 `kernel` 成功回拉并挂载 `mounted_assets.json` → 查看诊断矩阵 → 修改生成 `v2` 快照并复测 → 生成 `SkillPassport`。
  - [x] **T6.2 CI 同步**：
    - 在 Monorepo CI 中增加 `skill-studio/web` 的 `tsc + vitest + build` 检查（确保 5 服务 CI 全绿）。
  - [ ] **T6.3 真实 `blade-agent` 冒烟验证（可选，视环境就绪）**：
    - 在 `test-zt` 或本地配置 BA 凭据下，用 1 个真实 Skill + 代表场景跑通 `upload_session_skill` 动态挂载。

---

## Phase 2：AI 辅助改写闭环（L2 深度诊断）

### T7：`skill-studio/` 接入 L2 LLM 深度诊断与 `SKILL.md` Patch Diff 生成
- **范围**：`skill-studio/skill_studio/ai_advisor.py`（新增）、`skill-studio/skill_studio/app.py`、`skill-studio/web/`
- **目标**：在 L1 确定性证据基础上，提供「AI 一键诊断并生成修改 Diff」按钮（Human-in-the-loop，人工确认后应用）。
- **子项**：
  - [ ] **T7.1 新增 `ai_advisor.py`**：
    - 通过 OpenAI 兼容接口（环境变量 `SKILL_STUDIO_ADVISOR_BASE_URL / API_KEY / MODEL`）消费 L1 紧凑证据包；
    - 强制输出结构化 JSON（根因分类、证据锚点、Unified Diff 补丁、预期验收信号），未配置凭据时优雅降级不阻断主流程。
  - [ ] **T7.2 后端接口与前端集成**：
    - 新增 `POST /v1/benchmarks/{benchmark_id}/ai-suggest`；
    - 诊断页与编辑器页增加「AI 生成修改建议 Diff」按钮，支持预览 Diff 后一键「应用到编辑器」再手动保存复测。

---

## 验收总标准

1. **零耦合守卫**：`skill-studio/tests/test_studio.py` AST 边界测试 100% 通过，`kernel/` 与 `skill-studio/` 仅通过 HTTP 通信；
2. **闭环跑通**：从导入/编辑 Skill → 多模型 × `repeats` 稳定性压测 → 查看矩阵与 L1 归因 → 跳转 Kernel 轨迹 → 改写生成新快照两段式复测 → 签发 `SkillPassport` 全程可用；
3. **语义不变量**：不可变快照防篡改（SHA-256 校验）、`infra_error` 不污染通过率、未结算成本保持 `settling`；
4. **全量绿灯**：`kernel` pytest、`skill-studio` pytest、`skill-studio/web` tsc + vitest + build 全部通过。
