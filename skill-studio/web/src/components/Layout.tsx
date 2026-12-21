import type { ReactNode } from "react";
import { NavLink, useLocation } from "react-router-dom";
import { useTheme } from "../lib/theme";

function contextTab(pathname: string): string | null {
  if (pathname.startsWith("/benchmarks/")) return "稳定性矩阵与诊断";
  if (pathname.startsWith("/assets/")) return "改写与复测";
  return null;
}

/** 编辑页走 VS Code Web 风格全屏 IDE，不再受 1360px 居中容器限制。 */
export function isIdePath(pathname: string): boolean {
  return pathname.startsWith("/assets/") && pathname.endsWith("/edit");
}

export default function Layout({ children }: { children: ReactNode }) {
  const { theme, toggle } = useTheme();
  const { pathname } = useLocation();
  const context = contextTab(pathname);
  const onWorkbench = pathname === "/";
  const ide = isIdePath(pathname);

  return (
    <div className={ide ? "layout-root layout-root-ide" : "layout-root"}>
      <header className="topbar">
        <div className="brand">
          <div className="brand-logo">SS</div>
          <span>Octagon Skill Studio</span>
          <span className="brand-tag">能力提升 · 执行稳定</span>
        </div>

        <nav className="nav-tabs" aria-label="视图切换">
          <NavLink
            to="/"
            className={`nav-tab${onWorkbench ? " nav-tab-active" : ""}`}
            end
          >
            工作台
          </NavLink>
          {context ? (
            <span className="nav-tab nav-tab-active" aria-current="page">
              {context}
            </span>
          ) : null}
        </nav>

        <button className="btn btn-sm" type="button" onClick={toggle}>
          {theme === "dark" ? "切换浅色" : "切换深色"}
        </button>
      </header>

      <main className={ide ? "container container-ide" : "container"}>{children}</main>
    </div>
  );
}