# Skill Studio 设计文档：Skill 能力提升与多模型稳定性调优工作台

> **更新日期**：2026-12-21  
> **关联概念原型**：[`docs/reports/261221-skill-studio-concept.html`](../../docs/reports/261221-skill-studio-concept.html)  
> **范围**：打通 `skill-studio/` ↔ `kernel/` 闭环（本期不依赖 `blade-hub`，保留兼容字段以便后续即插即用）

---

## 1. 产品定位与核心目标

Skill Studio 的核心目标是 **提升 Skill 能力** 并 **保证多模型下的执行稳定**：

1. **横向验证（多模型 × 多次重复）**：
   - 将同一份不可变 Skill 快照搭配不同档位的模型（强模型基线如 Opus / 主力模型如 Qwen-Max / 弱或快模型如 DeepSeek-Flash），并支持设置 `repeats = 1 / 3 / 5`；
   - 弱模型常见的问题不是「永远失败」，而是「3 次里偶发 1 次漏步骤或不听话」。通过多次重复直接暴露偶发翻车（如 `3/3 稳定`、`2/3 偶发`、`0/3 不可用`）。
2. **纵向迭代（`v1 → v2 → v3` 演进与零回归）**：
   - 针对弱模型翻车点修改 `SKILL.md` 或辅助脚本，生成新的不可变快照；
   - 支持 **两段式复测**：先「只复测失败的弱模型」快速验证是否拉到 `3/3`，通过后再跑「全模型矩阵复测」确保强模型零回归。
3. **实用化认证输出（SkillPassport）**：
   - 汇总多模型兼容等级、稳定性通过率、硬门禁表现与已知失效边界，明确标注当前快照的「最低稳定可用模型」。

> **关于「无 Skill 对照组（A/B）」**：不作为默认或强制流程，避免高频调优 `v1 → v2 → v3` 时白跑对照组浪费时间和算力；后续如有需要仅作为可选能力保留。

---

## 2. 系统架构与模块边界

### 2.1 零源码耦合原则

- `skill-studio/` 与 `kernel/` 物理隔离（独立进程、独立 SQLite、独立依赖）；
- 所有跨服务交互严格走 HTTP 契约：
  1. `skill-studio → kernel`：`POST /api/v1/runs`（提交携带 `AssetRef` 的 `RunSpec`）；
  2. `kernel → skill-studio`：`GET /v1/snapshots/{snapshot_hash}`（内核按哈希回拉 Skill 文件并二次校验 SHA-256）；
  3. `skill-studio → kernel`：轮询 `GET /api/v1/attempts/{attempt_id}/evidence` 与 `GET /api/v1/attempts/{attempt_id}/verdict`；
  4. `skill-studio → kernel`：代理 `GET /api/envs` 与 `GET /api/models` 供工作台动态选择代表场景与模型。

### 2.2 不重造轮子原则

- **Skill Studio 负责**：资产与不可变快照管理、版本演进链与 Unified Diff、多模型 × 重复次数压测编排、稳定性矩阵与失败归因诊断、兼容性与稳定性证书签发。
- **Octagon Kernel 负责**：Skill 动态挂载、Agent 会话执行、L1/L2 硬门禁与 L3 评分、`EvidenceBundle / Verdict` 生成，以及 `kernel/web` 提供的完整 ATIF 轨迹、工具调用、Token 统计、Wire 抓包与 Office/PPTX 产物预览。
- Studio 矩阵中的每一次执行结果圆点，点击均可一键跳转到 `kernel/web/runs/{run_id}` 查看完整执行细节。

---

## 3. 分层设计

### 3.1 `kernel/` 侧最小改造：让 `RunSpec.assets` 真正挂载生效

当前 `kernel/backend/v1_runs.py` 接收 `RunSpec.assets` 后未向下透传。打通闭环需补齐：

1. **新增 `SKILL_STUDIO_BASE_URL` 配置与 `kernel/backend/asset_resolver.py`**：
   - 当 `RunSpec.assets` 非空时，按 `snapshot_hash` 调用 `GET {SKILL_STUDIO_BASE_URL}/v1/snapshots/{snapshot_hash}` 获取文件清单（`content.files: [{path, content, encoding?, executable?}]`）；
   - 校验路径安全（防路径穿越）与 SHA-256 哈希；
   - 将挂载元数据写入 `attempt_dir / "mounted_assets.json"`，保证可追溯。
2. **挂载到 Agent 会话**：
   - **`blade-agent`（首期核心）**：在 `adapters/blade_service.py` 创建独立会话（`memory_enabled=False`）后，调用 `client.upload_session_skill(session_id, name=f"studio/{asset_id}", files=files)`，并在 `chat()` 中附带 `refs=[{"provider": "skill", "id": name, "label": name}]`；
   - **CLI Agents（后续扩展）**：将快照文件物化到隔离 `skill_workspace/.agents/skills/<asset_id>/`。

### 3.2 `skill-studio/` 后端升级

在保留现有 `/v1/*` 接口兼容性的基础上增量补齐：

1. **异步多模型压测与终态轮询**：
   - `POST /v1/benchmarks` 支持默认异步模式（返回 `202 Accepted` + `benchmark_id`），后台并发提交各模型 × `repeats` 的 `RunSpec`；
   - `OctagonClient.collect_attempt` 升级为终态轮询：等待 `EvidenceBundle.execution_status` 离开 `queued / running / scoring` 后再拉取最终 `Verdict`；
   - `GET /v1/benchmarks/{id}` 实时返回每个 `model × repeat` 的状态与 `run_id`，支持前端进度刷新与外链跳转。
2. **快照演进链与编辑/导入**：
   - `snapshots` 支持可选 `parent_snapshot_hash` 与 `note`（记录 `v1 → v2 → v3` 改动说明）；
   - `POST /v1/assets/{id}/import-zip`：上传 Skill ZIP 直接生成不可变快照；
   - `GET /v1/snapshots/diff?left=&right=`：返回逐文件 Unified Diff。
3. **稳定性诊断与两段式复测**：
   - `GET /v1/benchmarks/{id}/diagnosis`：按模型聚合通过率（如 `3/3` / `2/3`）、均分、高频失败硬门禁（L1/L2）、软发现（L3）与 `requested_changes`；若存在上一版快照的评测，自动输出 `v(n-1) → v(n)` 提升与回归对比；
   - `POST /v1/benchmarks/{id}/retest`：传入新 `snapshot_hash` 与范围（`scope: "failed_only" | "all"`），一键复测失败模型或全模型矩阵。
4. **Kernel 目录代理**：
   - `GET /v1/kernel/envs`、`GET /v1/kernel/models` 透传内核可用场景、任务与模型列表。

### 3.3 `skill-studio/web/` 极简前端（React + Vite + Tailwind，中文 + 明暗主题）

只保留 3 个核心页面：

1. **工作台（`/`）**：Skill 列表、版本演进总览表（各版本在强/中/弱模型上的通过率）、发起多模型 × 重复次数评测表单；
2. **稳定性矩阵与诊断页（`/benchmarks/:id`）**：总体稳定性 KPI、多模型逐次结果矩阵（圆点直达 `kernel/web/runs/{run_id}`）、弱模型翻车归因与优化建议、兼容稳定性证书卡片；
3. **改写与复测页（`/assets/:id/edit`）**：左栏文件树 + `SKILL.md` 编辑器（可切换相对上一版的 Diff 视图），右栏常驻上次失败归因清单，底部一键「保存新快照 · 仅复测失败模型」或「全矩阵复测」。

---

## 4. 归因引擎与优化闭环设计

只给出「得分」或「门禁失败」不足以指导 Skill 作者改写 `SKILL.md`。归因引擎的核心任务是回答：**挂了这份 Skill 为什么还是跑偏？根因在哪一层？应该怎么改？**

### 4.1 失败根因分类（Failure Taxonomy）

所有评测观测先自动剔除 `infra_error`（网络断开、限流、底座异常等环境故障，绝不误导作者修改 Skill），其余能力/稳定性失败统一归因到 4 类可执行根因：

| 根因类别 | 典型表现（尤其在弱模型上） | 对应优化方向 |
|---|---|---|
| `instruction_drift`（指令遵循漂移） | 强模型按 `SKILL.md` 跑完 Step 1→2→3，弱模型偶发跳过某一步（如漏跑自检脚本） | 把软建议改为强制 Checklist / 完成门禁；把靠自觉的判断**下沉为确定性脚本** |
| `script_bug`（工具 / 脚本缺陷） | 模型按要求调用了 Skill 自带脚本，但脚本报错（参数不兼容、缺依赖、异常未处理） | 修复脚本容错与清晰报错信息，使弱模型遇到异常也能自愈 |
| `prompt_overload`（指令过载 / 冲突） | `SKILL.md` 过长（堆砌长示例）或规则冲突，稀释弱模型注意力、引发死循环 | 精简主指令，将长示例拆至按需读取的 `references/`，消除冲突条款 |
| `trigger_miss`（触发 / 上下文缺失） | 模型未触发或未读到关键约束，或约束位于末尾被长对话冲掉 | 优化 frontmatter `description` 触发描述，将硬约束前移到开头 |

### 4.2 两层归因架构：确定性证据先行 + LLM 深度诊断

为兼顾**可解释性、低成本与可落地性**，归因分为两层：

#### L1 层：确定性证据提取（零模型成本，每次评测自动运行）
直接消费 `kernel/` 产出的 `EvidenceBundle + Verdict + ATIF 轨迹`：
1. **故障分层标签**：自动区分 **「弱模型专属失败」**（强模型 `3/3` 通过、弱模型失败 → 高概率指令漂移或缺少脚本兜底）与 **「全模型共性失败」**（强模型也失败 → Skill 设计或脚本存在硬伤）；
2. **脚本合规性审计**：扫描 Skill 快照自带脚本（如 `scripts/*.py`），自动核对每次运行的 ATIF `tool_calls` 是否调用、调用次数与 `exit code`；
3. **成功 vs 失败轨迹 Diff（Golden vs Failed）**：对比同场景下通过与失败的执行记录，提取工具调用序列差异、轮次/Token 异常增幅与首次偏离步骤。

#### L2 层：LLM 深度诊断与 `SKILL.md` 改写补丁（按需触发，高信噪比）
将 L1 提炼的紧凑证据包（带行号的 `SKILL.md` + 稳定性矩阵 + 失败门禁 + 脚本报错片段 + 工具序列 Diff，而非原始全量日志）输入诊断模型，强制输出结构化 JSON：
- **根因标签与证据锚点**：精确指向 `attempt_id`、`step_id`（可一键跳转 `kernel/web` 核实）以及 `SKILL.md` 具体行号；
- **可直接预览的 Unified Diff 补丁**：针对 `SKILL.md` / 脚本给出最小化修改草案；
- **预期验收信号**：明确改完复测应达成的可验证条件（如「Flash `3/3` 均调用 `check_layout.py` 且 `no_text_overflow_overlap` 通过」）。

### 4.3 三阶段优化闭环演进

1. **阶段 1（首期必做）**：L1 确定性归因 + 分栏编辑器手动改写 + **两段式复测**（先「仅复测失败弱模型」快速验证 → 拉到 `3/3` 后再「全矩阵复测」确保强模型零回归）；
2. **阶段 2（Human-in-the-loop 提效）**：接入 L2「AI 一键诊断 & 生成修改 Diff」，人工审阅/微调后一键应用生成新快照并自动触发复测；
3. **阶段 3（预算受控自动搜索）**：设定目标（如弱模型 `3/3` 且强模型零回归）与成本上限，后台自动循环「诊断 → 生成候选 Patch 快照 → 弱模型筛选 → 全矩阵验收」，将最优快照提交人工确认发布。

---

## 5. 数据语义不变量

- **快照不可变**：已评测的快照绝不被后续编辑覆盖，所有历史记录永久绑定 `snapshot_hash`；
- **`infra_error` 不污染能力统计**：底座或网络故障自动剔除出通过率与均分计算，单独记录在失效边界；
- **成本诚实原则**：未完成结算的成本保持 `settling` 标记，不估算偏小假数。
