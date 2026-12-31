# App Audit Web

Octagon App Audit 的生产可用度体检控制台与看板（中文界面，零外链 / 零 CDN）：

- 技术栈：React 18 + TypeScript + Vite 5 + Tailwind CSS 3 + React Router 6 + Vitest 4 + Testing Library
- 视觉规范：沿用 [`docs/app-audit/concept-console.html`](../../docs/app-audit/concept-console.html) 的深 / 浅色设计令牌、卡片布局与信息架构
- 后端：`app-audit` FastAPI 服务（默认 `http://127.0.0.1:8040`），前端只通过 `/api` HTTP 接口交互
- 相关文档：[`docs/app-audit/`](../../docs/app-audit/README.md) ｜ [`app-audit/README.md`](../README.md)

## 页面

| 路由 | 页面 | 职责 |
|---|---|---|
| `/` | 总览看板 | 4 个 KPI（含平均生成 Token 消耗）、全部体检记录表（以 `场景 + 模型 + 时间` 构成唯一键，含 `生成 Token` 列，支持筛选与行点击下钻）、高频通病排行榜与问题根因分布 |
| `/audits/:auditId` | 制品体检详情 | 中文结论 Hero、生成 Token 开销统计条（BA 口径）、Layer 2 深度试跑实时进度（4 阶段 + Mission 卡片 + 补充发起入口）、五维底线得分（含覆盖度标识 `仅只读巡检` / `未覆盖`）、探针执行回执、内嵌 Bug 清单（可复现步骤 + 现场截图 Lightbox）与报告导出 |
| `/new` | 发起新体检 | 对话链接自动解析（推荐，含 BA `/stats` Token 回显与域名鉴权复用）或手动填写外部 Web 制品，配置 Layer 1 探针与 Layer 2（Leader + 多视觉 Worker 节点/CLI/并发）并发起体检 |
| `/runners` | 执行节点 | 网络连通提示、一键生成 Towery 风格一次性配对命令（`curl \| AUDIT_ENROLL_CODE=... sh`）、共享节点池管理（`claude / codex / agy / opencode` + Playwright 探测徽章、并发上限调整、暂停/恢复接单与移除） |

## 接口约定

| 方法 | 路径 | 用途 |
|---|---|---|
| `GET` | `/api/dashboard` | 返回 `kpis`（含 `avg_tokens`）/ `items` / `scenarios` / `models` / `top_defects` / `root_cause_distribution`；若后端仅提供 `/api/audits` 会自动降级为本地聚合 |
| `GET` | `/api/audits/{audit_id}` | 体检报告详情（`conclusion_label`、`token_usage`、五维含覆盖度、探针、缺陷与复现步骤） |
| `POST` | `/api/audits` | 提交 `AuditTarget`（含 `credential_host`、`token_usage`、`layer2`）发起黑盒体检，返回 `AuditReport` |
| `POST` / `GET` | `/api/audits/{audit_id}/layer2` | 对已有体检补充触发 Layer 2 深度试跑 / 轮询实时阶段、Mission 进度与执行日志 |
| `GET` | `/api/audits/{audit_id}/report.md` | 复制 Markdown 成绩单 |
| `GET` | `/api/audits/{audit_id}/bug-list.html` / `bug-list.md` | 导出 Bug 清单 |
| `GET` | `/api/audits/{audit_id}/screens/{basename}` | 缺陷步骤现场截图 |
| `GET` / `POST` | `/api/credentials` | 查询脱敏后的已保存鉴权 / 以 `{ host, auth_value, label }` 保存域名鉴权 |
| `POST` | `/api/resolvers/blade-agent` | 以 `{ chat_url, auth, credential_host, save_credential }` 从对话链接自动解析被测制品参数与 Token 统计（`ResolveResult`） |
| `GET` / `PATCH` / `DELETE` | `/api/runners` / `/api/runners/{id}` | 查看在线执行节点、调整并发上限、暂停/恢复接单、移除节点 |
| `POST` | `/api/runners/enroll-codes` | 生成 15 分钟一次性 `AUDIT_ENROLL_CODE` 与本机一键安装配对命令 |

## 开发

```bash
npm install
npm run dev
```

开发服务器把 `/api` 与 `/health` 代理到 `http://127.0.0.1:8040`；需要指向其他后端时：

```bash
APP_AUDIT_BACKEND_URL=http://127.0.0.1:9040 npm run dev
```

## 校验

```bash
npx tsc -b
npm test
npm run build
```

`npm run build` 产物在 `dist/`，可由 `app-audit` 服务静态托管（SPA fallback）。

## 主题与零外链

- 深色为默认主题；切换后写入 `localStorage['app-audit-theme']`（`light` / `dark`），首屏由 `index.html` 内联脚本提前应用，避免闪烁。
- `index.html` 与 CSS 不引用任何外部 CDN / 字体服务，字体使用系统中文与 UI 字体栈，样式全部由本地 Tailwind 构建。

## 目录

```text
src/
  api/          # /api 契约类型、容错归一化与 fetch 客户端
  components/   # 顶栏布局、Toast、状态占位、截图 Lightbox
  lib/          # 主题、格式化、评分结论 / 缺陷复现文案工具
  pages/        # 总览看板 / 制品体检详情 / 发起新体检 / 执行节点
  test/         # Vitest setup（localStorage 内存 shim）
  App.test.tsx  # 看板、详情、新体检与执行节点的 Vitest 组件测试（9 条，mock fetch）
```
