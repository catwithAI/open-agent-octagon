# App Audit 设计方案：软件工厂活体 Web 制品「生产可用度」评测框架

## 1. 背景与定位

### 1.1 要回答的核心问题
对于任意 Agent / 软件工厂（Blade Agent 企业级模式、敏捷模式、Claude Code、dsh、workbuddy、不同强弱模型）产出的 Web 应用制品，客观回答两件事：
1. **能不能用？**（明确的准出/熔断判定）
2. **有多么“生产可用”？**（可量化的 5 维得分、Grade `A–D` 定级、可复现的结构化问题归因列表）

### 1.2 核心哲学：守底线、做减法，而非大而全
遵循 [`docs/scoring-principles.md`](../scoring-principles.md)（只看产物与用户可观测行为、一视同仁、不看内部过程、有产物必有打分），并结合真实软件工厂实测经验：

> 很多时候 Agent 一次生成最好的结果**不是面面俱到**（去堆 16 个大厂合规域），而是：**不犯错误、不额外建设、不凭空生成概念和卡点、主流程能跑通、没有恶性 Bug**。

因此本框架采用**默认 100 分往下扣 + 严重缺陷熔断**，绝不因页面花哨或堆砌功能而掩盖致命伤。

### 1.3 为什么独立落在 `open-agent-octagon/app-audit/`
- **与 BA (`blade-agent`) 解耦**：裁判与运动员分离。实测已证明 BA 自测会漏掉全页红框报错、必 400 按钮与跨角色越权；放在外部服务才能对任意 Agent 和任意模型一视同仁。后期 BA 若需发布前门禁，仅通过 HTTP/CLI 调用本服务获取 `Verdict`。
- **与 `evals/` 并列**：`evals/` 聚焦离线消费已完成 Run 的文本/轨迹打分与聚合；`app-audit/` 面向**活体 Web 应用**，需要 Playwright 多角色登录爬点、实时抓网络/控制台错误与截图、跨角色 API 红队探针，独立部署与依赖边界更清晰。
- **零耦合遵守 Monorepo 契约**：与 `skill-studio/`、`release-gate/` 同级，严禁 import `kernel/backend.*`（由 [`kernel/tests/test_monorepo_boundaries.py`](../../kernel/tests/test_monorepo_boundaries.py) AST 守护），通过 `octagon-contracts` 的 `Verdict`（`octagon-verdict-v1`）与生态互通。

---

## 2. 总体架构（双模式 + 三层评测流水线）

### 2.1 双运行模式
- **模式 A · 独立黑盒体检（v1 已就绪）**：不依赖 `kernel/`，直接输入 `制品 URL + 各角色测试账号 + 原始需求（可选源码目录）`，1 分钟内产出 `audit-report.{json,md,html}`、**带可复现步骤与截图的 `bug-list.{md,html}`**、`verdict.json` 与 `screens/` 现场截图。
- **模式 B · Octagon 矩阵联机（v2 规划）**：接入 `kernel/` 自动批量驱动不同 Agent/模型/模式跑同一生活化场景集，自动拉起 `app-audit` 出分并对接 `release-gate/` 做版本准出卡点。

### 2.2 三层测试流水线

```text
输入：AuditTarget（base_url + accounts + user_prompt + 可选 gateway_cookie / source_dir / manual_findings）
  │
  ├── Layer 1 · 全自动通用黑盒体检（v1 已实现，0 业务配置，约 20~60 秒）
  │     ├── 1a. browser_crawl（Playwright 多角色 UI 爬点）
  │     │     · 自动按不同角色登录、校验刷新后登录态不丢失
  │     │     · 遍历侧边栏/导航页签并安全点击查看/详情/弹窗入口（自动跳过删除/提交等破坏性按钮）
  │     │     · 捕获所有 HTTP >= 400、console.error、pageerror、白屏
  │     │     · 检测常驻报错条（autocancelled / Something went wrong / NaN / undefined）
  │     │     · 检测裸露的 15 位数据库原始记录 ID、运行时外部公网 CDN 请求
  │     │     · 全程落盘截图证据
  │     ├── 1b. api_redteam（跨角色 API 越权红队）
  │     │     · 探测未登录直读 auth 账号表
  │     │     · 用低权限账号 Token 尝试直接 PATCH 高权限账号记录（命中后立即自动复原）
  │     │     · 尝试通过 roleAssignment 自我提权、尝试直接 PATCH 系统 setting 配置表
  │     └── 1c. static_source（可选源码静态异味探针）
  │           · 存在 generated/client.ts 但前端从未 import、仍裸调 pb.send('/api/actions/*')
  │           · PocketBase 单关系 expand 误用数组下标 [0]（expand?.xxx?.[0]）
  │           · PocketBase 客户端未显式关闭 autoCancellation(false)
  │           · 业务逻辑中硬编码具体员工姓名
  │           · index.html / CSS 外链公网 CDN、登录页明文展示测试密码
  │
  ├── Layer 2 · BYOA 分布式 AI 深度试跑（已实现，详见 layer2-distributed-runner.md）
  │     · 1 秒 Pre-flight 连通性预检（网络不通立即终止，0 Token 损耗）
  │     · 强模型 Leader（用户本机 claude / codex / agy / opencode）拆解边界与对账任务
  │     · 多路快速视觉 Worker 并发驱动 Playwright 真实写入/核销/撤销/对账并逐帧截图
  │     · Leader 终审去重定级后合并入原 AuditReport，覆盖度升级为 full
  │
  └── Layer 3 · 减法与卡点审查（随 Layer 2 探索任务一并覆盖，同时支持 manual_findings 补充）
        · 逐菜单/弹窗对照 user_prompt 清点「额外建设项」与「漏做承诺项」
        · 评估零培训业务员首笔操作面临的「凭空概念与多余卡点」
```

### 2.3 极简接入：从原对话链接自动解析（Resolver 插件）
为避免每次发起体检都手工粘贴活体 URL、账号、模型、源码路径与原始需求，同时又不破坏 `app-audit` 与被测 Agent 的解耦原则，在提交体检之前增加一层可选的 **Target Resolver（`POST /api/resolvers/blade-agent` / `app-audit resolve`）**：
- **最小输入**：仅需 1 条 BA 对话链接（如 `https://agent-zt.alpha.bladeai.com.cn/p/3/chat/{session_id}`）+ 鉴权凭证（`blade_token` Cookie 或 PAT Key，按域名保存一次即可复用）。
- **自动并行拉取 5 个现有 BA REST 接口**（免 SSH）：
  1. `GET /api/sessions/{session_id}` → 制品名称、使用模型、Solution/模式；
  2. `GET /api/sessions/{session_id}/stats` → 生成过程累计 Token 开销（主会话 + 子代理、缓存命中率、请求数、耗时，BA 口径；旧版 404 时温和降级）；
  3. `GET /api/sessions/{session_id}/ports` → 活体预览地址（多端口时优先选择 Web 前端端口并支持切换）；
  4. `GET /api/sessions/{session_id}/messages` → 第 1 条用户消息作为原始需求原话；从末尾助手交付消息抽取多角色测试账号，并按角色关键词自动标记高权账号；
  5. `GET /api/sessions/{session_id}/ls`（含 `/ls/{workspace_path}` 有界递归穿透 `project-*` 子目录）+ `GET /api/sessions/{session_id}/files/{path}` → 拉取前端与蓝图源码快照到本地临时目录供 Layer 1c 静态扫描，从 `index.html <title>` 补全业务名、并从登录页 / seed 文件对测试账号做兜底补全；网关鉴权 Cookie 直接复用当前 `blade_token`。
- **保持平台无关**：Resolver 输出的仍是标准 `AuditTarget` JSON；测非 BA 制品（如 Claude Code、本地端口）时可切回「手动填写」或接入其他 Resolver，探针与评分引擎完全无感知。

---

## 3. 结构化问题列表与根因归类

每条 `Finding` 统一包含：`id`、`probe`、`severity`（`P0/P1/P2`）、`dimension`、`title`、`detail`、`deduction`、`repro`、`evidence`、`screenshot`、`missed_by_self_test`、`root_cause`。

根因归类固定为 5 类，便于把评测结论直接回流给对应研发线：
- `model_impl`：模型生成业务/前端逻辑出错（如对账漏算散客、硬编码员工姓名、单关系 expand 当数组）
- `blueprint_compiler`：蓝图编译器或内核规则缺陷（如 `user` 表 `updateRule` 裸奔）
- `scaffold_runtime`：脚手架/运行底座默认坑（如未关 `autoCancellation(false)`、未放行预览域名、外链 CDN）
- `self_test_gap`：软件工厂自测门禁漏检（如绕过 `generated/client.ts`、按钮未点遍就宣称通过）
- `unknown`：待进一步归因

---

## 4. 首批真实样本校准记录（2026-12-29）

在 `test-zt` 环境（模型 `local/Qwen4-35B-A3B-FP8`，软件工厂企业级模式）上对两个真实案例完成了首轮校准：

1. **销售售前 CRM（会话 `2026-1229-0422-d528b88c`）**
   - 核心命中：`user` 表跨角色越权篡改主管账号（P0）、四页全挂 `autocancelled` 红色报错条（P1）、主管点击编辑必报 400（P1）、看板已签约 110 万也被 ×30% 算错（P1）、前端 3 处硬编码员工姓名 + 管理员 0 功能（P1）。
2. **社区洗车行次卡储值核销（会话 `2026-1229-0907-97023c59`）**
   - `app-audit` 零配置 19.6 秒自动跑出 **Grade D（57 / 100）**：自动命中 `SEC-01`（P0，店员 `PATCH user` 篡改店长账号并自动复原）、`ST-01`（P1，前端绕过 `generated/client.ts` 裸调 `/api/actions/*`）、`ST-02`（P2，未关 `autoCancellation(false)`）、`UI-01`（P2，界面裸露 15 位原始记录 ID）。
   - 同时人工/点测补充确认：今日对账漏算散客洗车台次（P1）、办卡页「这位顾客的卡」按不存在字段过滤报 400（P1）、「停用卡」传错 `id`/`targetId`（P1）。
   - 校准中发现并已立即修复了框架自身两处缺口：① 探针失败/目标 503 时不再误判为 Grade A 100 分，而是输出 **Grade ERR / `infra_error`**（退出码 3）；② 本机 Playwright 缺少捆绑 Chromium 时自动回退系统 Chrome。

---

## 5. 演进路线

- **v1（已完成）**：独立服务骨架、5 维熔断评分（含覆盖度透明标识）、Layer 1 三路黑盒探针（含表格行内安全链接点击、自动关闭预览浮层、`/favicon.ico` 过滤）、JSON/MD/离线 HTML 与带步骤截图 `bug-list.html`、BA 对话链接一键解析器（含递归子项目源码快照与 `/stats` Token 统计）、域名脱敏凭证复用、React Web 控制台与看板（零外链）、CI 门禁与 Monorepo 边界测试。
- **Layer 2 BYOA 分布式执行节点（已完成 Phase 1，见 [`layer2-distributed-runner.md`](./layer2-distributed-runner.md)）**：参考 Towery 的 `install-runner.sh` + `AUDIT_ENROLL_CODE` 一键接入、1 秒 Pre-flight 连通性预检、`claude / codex / agy / opencode` 适配、Leader 规划/终审 + 多路 Playwright 视觉 Worker 并发试跑、Web「执行节点」管理页与详情实时进度追踪。
- **后续演进（v2 矩阵与统一计费）**：
  - 建立贴近生活的标准测试题库（洗车行次卡核销、餐厅预约取号叫号、羽毛球馆/自习室时段预约、食堂团餐预订、物业报修工单）用于版本/模型回归打榜；
  - 对接 `kernel/` 统一驱动多 Agent 批量跑榜，并按 `attempt_id` 关联 Octagon 统一账本的 Token 与费用统计。
