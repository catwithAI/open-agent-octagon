import type { ReactNode } from "react";
import { NavLink, useLocation } from "react-router-dom";
import { useTheme } from "../lib/theme";

function contextTab(pathname: string): string | null {
  if (pathname.startsWith("/benchmarks/")) return "稳定性矩阵与诊断";
  if (pathname.startsWith("/assets/")) return "改写与复测";
  return null;
}

export default function Layout({ children }: { children: ReactNode }) {
  const { theme, toggle } = useTheme();
  const { pathname } = useLocation();
  const context = contextTab(pathname);
  const onWorkbench = pathname === "/";

  return (
    <div style={{ minHeight: "100vh" }}>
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

      <main className="container">{children}</main>
    </div>
  );
}