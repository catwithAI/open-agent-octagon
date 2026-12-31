import type { ReactNode } from "react";
import { Link, useLocation } from "react-router-dom";
import { useTheme } from "../lib/theme";

/**
 * 全局顶栏：品牌 + 3 个主导航 Tab（总览看板 / 发起新体检 / 执行节点）+ 深浅色切换 + 新建体检按钮。
 * 进入详情页（/audits/:id）时保持「总览看板」高亮，详情只能从看板下钻进入。
 */
export default function Layout({ children }: { children: ReactNode }) {
  const { theme, toggle } = useTheme();
  const { pathname } = useLocation();
  const dashboardActive = pathname === "/" || pathname.startsWith("/audits/");
  const newActive = pathname === "/new";
  const runnersActive = pathname === "/runners" || pathname.startsWith("/runners/");

  return (
    <div className="app-shell">
      <header className="topbar">
        <Link to="/" className="brand" aria-label="Octagon App Audit 首页">
          <span className="brand-logo">AA</span>
          <span>Octagon App Audit</span>
          <span className="brand-tag">生产可用度</span>
        </Link>

        <nav className="nav-tabs" aria-label="主导航">
          <Link
            to="/"
            className={`nav-tab${dashboardActive ? " nav-tab-active" : ""}`}
            aria-current={dashboardActive ? "page" : undefined}
          >
            总览看板
          </Link>
          <Link
            to="/new"
            className={`nav-tab${newActive ? " nav-tab-active" : ""}`}
            aria-current={newActive ? "page" : undefined}
          >
            发起新体检
          </Link>
          <Link
            to="/runners"
            className={`nav-tab${runnersActive ? " nav-tab-active" : ""}`}
            aria-current={runnersActive ? "page" : undefined}
          >
            执行节点
          </Link>
        </nav>

        <div className="top-actions">
          <button type="button" className="btn btn-sm" onClick={toggle}>
            {theme === "dark" ? "切换浅色" : "切换深色"}
          </button>
          <Link to="/new" className="btn btn-primary btn-sm">
            + 新建体检
          </Link>
        </div>
      </header>

      <main className="container">{children}</main>
    </div>
  );
}
