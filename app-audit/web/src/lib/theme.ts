import { useCallback, useEffect, useState } from "react";

export type Theme = "light" | "dark";

/** 与 index.html 首屏内联脚本使用同一个 key，避免主题闪烁。 */
export const THEME_STORAGE_KEY = "app-audit-theme";

function isTheme(value: unknown): value is Theme {
  return value === "light" || value === "dark";
}

/** 读取持久化主题；默认深色（与概念原型令牌保持一致）。 */
export function resolveInitialTheme(): Theme {
  try {
    const stored = window.localStorage.getItem(THEME_STORAGE_KEY);
    if (isTheme(stored)) return stored;
  } catch {
    // localStorage 可能不可用（隐私模式 / 沙箱 iframe）。
  }
  return "dark";
}

export function persistTheme(theme: Theme): void {
  try {
    window.localStorage.setItem(THEME_STORAGE_KEY, theme);
  } catch {
    // 持久化失败不影响当前主题生效。
  }
}

export function applyTheme(theme: Theme): void {
  document.documentElement.dataset.theme = theme;
}

export function useTheme(): { theme: Theme; toggle: () => void } {
  const [theme, setTheme] = useState<Theme>(resolveInitialTheme);

  useEffect(() => {
    applyTheme(theme);
  }, [theme]);

  const toggle = useCallback(() => {
    setTheme((current) => {
      const next: Theme = current === "dark" ? "light" : "dark";
      persistTheme(next);
      return next;
    });
  }, []);

  return { theme, toggle };
}
