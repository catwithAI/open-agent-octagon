import { useEffect, useState } from 'react';
import { Link, NavLink, Outlet, useLocation } from 'react-router-dom';
import { getHealth } from '../api/client';
import type { Health } from '../api/types';
import { useTheme } from '../lib/theme';

function SunIcon() {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      <circle cx="12" cy="12" r="4.2" />
      <path d="M12 2.6v2.2M12 19.2v2.2M2.6 12h2.2M19.2 12h2.2M5.4 5.4l1.6 1.6M17 17l1.6 1.6M18.6 5.4L17 7M7 17l-1.6 1.6" />
    </svg>
  );
}

function MoonIcon() {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      <path d="M20.5 14.6A8.6 8.6 0 0 1 9.4 3.5a8.6 8.6 0 1 0 11.1 11.1Z" />
    </svg>
  );
}

export function Layout() {
  const [health, setHealth] = useState<Health | null>(null);
  const [offline, setOffline] = useState(false);
  const { theme, toggle } = useTheme();
  const { pathname } = useLocation();

  useEffect(() => {
    let active = true;
    const load = async () => {
      try {
        const payload = await getHealth();
        if (active) {
          setHealth(payload);
          setOffline(false);
        }
      } catch {
        if (active) setOffline(true);
      }
    };
    void load();
    const timer = setInterval(() => void load(), 15_000);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, []);

  const displayOnly = health?.display_only === true;
  const healthy = health?.ok === true;
  const healthTone = offline || (health !== null && !healthy)
    ? 'down'
    : health
      ? 'up'
      : 'checking';
  const healthLabel =
    offline || (health !== null && !healthy)
      ? '内核异常'
      : health
        ? displayOnly
          ? '只读模式'
          : '内核正常'
        : '检测中…';

  const dark = theme === 'dark';
  const themeToggleLabel = dark ? '浅色' : '深色';

  return (
    <div className="shell">
      <header className="topbar">
        <Link to="/" className="brand" aria-label="Octagon 执行内核首页">
          <span className="brand-mark" aria-hidden="true">
            ◈
          </span>
          <span>Octagon 执行内核</span>
        </Link>

        <nav className="nav" aria-label="主导航">
          <NavLink to="/" end className={({ isActive }) => (isActive || pathname.startsWith('/runs') ? 'active' : '')}>
            执行记录
          </NavLink>
          <NavLink to="/envs" className={({ isActive }) => (isActive ? 'active' : '')}>
            场景目录
          </NavLink>
        </nav>

        <div className="topbar-right">
          <span className={`health health-${healthTone}`} title={healthLabel}>
            <span className="health-dot" aria-hidden="true" />
            <span className="health-label">{healthLabel}</span>
          </span>
          <button
            type="button"
            className="theme-toggle"
            onClick={toggle}
            aria-label="切换明暗主题"
            title={dark ? '切换到浅色主题' : '切换到深色主题'}
          >
            {dark ? <SunIcon /> : <MoonIcon />}
            <span>{themeToggleLabel}</span>
          </button>
          {displayOnly ? (
            <button type="button" className="btn btn-primary is-disabled" disabled>
              + 新建执行
            </button>
          ) : (
            <Link to="/new" className="btn btn-primary">
              + 新建执行
            </Link>
          )}
        </div>
      </header>

      <main className="page">
        <Outlet />
      </main>
    </div>
  );
}