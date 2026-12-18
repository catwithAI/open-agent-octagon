import { useEffect, useState } from 'react';
import { Link, NavLink, Outlet } from 'react-router-dom';
import { getHealth } from '../api/client';
import type { Health } from '../api/types';

export function Layout() {
  const [health, setHealth] = useState<Health | null>(null);
  const [offline, setOffline] = useState(false);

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
      ? 'Kernel offline'
      : health
        ? 'Kernel online'
        : 'Checking kernel';

  return (
    <div className="shell">
      <header className="topbar">
        <Link to="/" className="brand" aria-label="Octagon Kernel home">
          <span className="brand-mark" aria-hidden="true">
            ◈
          </span>
          <span>Octagon Kernel</span>
        </Link>

        <nav className="nav" aria-label="Primary">
          <NavLink to="/" end className={({ isActive }) => (isActive ? 'active' : '')}>
            Runs
          </NavLink>
          <NavLink to="/envs" className={({ isActive }) => (isActive ? 'active' : '')}>
            Envs
          </NavLink>
        </nav>

        <div className="topbar-right">
          <span className={`health health-${healthTone}`} title={healthLabel}>
            <span className="health-dot" aria-hidden="true" />
            <span className="health-label">{healthLabel}</span>
          </span>
          {displayOnly ? <span className="badge badge-neutral">Read-only</span> : null}
          {displayOnly ? (
            <button type="button" className="btn btn-primary is-disabled" disabled>
              + New Run
            </button>
          ) : (
            <Link to="/new" className="btn btn-primary">
              + New Run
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