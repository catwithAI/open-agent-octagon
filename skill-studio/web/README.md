# Skill Studio Web

Skill Studio 的极简 3 页中文工作台：管理不可变 Skill 快照、跑多模型 × 多次重复的稳定性评测、查看 L1 归因与 `SkillPassport`，并针对失败模型改写复测。

- 技术栈：React 18 + TypeScript + Vite + Tailwind CSS + React Router + Vitest + Testing Library
- 视觉规范：沿用 [`261221-skill-studio-concept.html`](../../docs/reports/261221-skill-studio-concept.html) 的深 / 浅色令牌与卡片布局
- 相关文档：[`docs/skill-studio/`](../../docs/skill-studio/README.md) ｜ [`skill-studio/README.md`](../README.md)
- 后端：`skill-studio`（默认 `http://127.0.0.1:8090`），前端只通过 `/v1` HTTP 契约交互

## 页面

| 路由 | 页面 | 职责 |
|---|---|---|
| `/` | 工作台 | Skill 列表与稳定性徽章、`v1 → vN` 版本演进表、导入 ZIP / 新建 Skill、发起多模型稳定性评测 |
| `/benchmarks/:id` | 稳定性矩阵与诊断 | 运行中每 2 秒轮询进度；完成后渲染 KPI、逐模型稳定性矩阵（圆点直达 Kernel 轨迹）、L1 归因与证书 |
| `/assets/:id/edit` | 改写与复测 | 文件树 + 编辑器、本地 / 服务端 Diff、右侧失败归因，保存新快照并仅复测失败模型或全矩阵复测 |

## 开发

```bash
npm install
npm run dev
```

开发服务器把 `/v1` 与 `/healthz` 代理到 `http://127.0.0.1:8090`；需要指向其他后端时：

```bash
SKILL_STUDIO_BACKEND_URL=http://127.0.0.1:9090 npm run dev
```

## 校验

```bash
npx tsc -b
npm test
npm run build
```

`npm run build` 产物在 `dist/`，可由 `skill-studio` 通过 `SKILL_STUDIO_WEB_DIST` 静态托管（SPA fallback）。

## 主题

深色为默认主题；切换后写入 `localStorage['skill-studio-theme']`（`light` / `dark`），首屏由 `index.html` 内联脚本提前应用，避免闪烁。

## 目录

```text
src/
  api/          # /v1 契约类型与 fetch 客户端
  components/   # 布局、徽章、Toast、加载/错误态
  lib/          # 主题、格式化、本地 Diff、L1 归因归一化
  pages/        # 工作台 / 稳定性矩阵与诊断 / 改写与复测
  __tests__/    # 3 个视图的 Vitest 组件测试（mock fetch）
```