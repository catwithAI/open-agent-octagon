import { type ReactElement, useCallback, useEffect, useRef, useState } from "react";

export type ToastTone = "success" | "error";

export interface ToastApi {
  show: (message: string, tone?: ToastTone) => void;
  node: ReactElement | null;
}

/** 轻量 Toast：成功 / 失败提示 3.4 秒后自动消失。 */
export function useToast(duration = 3400): ToastApi {
  const [toast, setToast] = useState<{ message: string; tone: ToastTone } | null>(null);
  const timer = useRef<number | null>(null);

  const show = useCallback(
    (message: string, tone: ToastTone = "success") => {
      if (timer.current !== null) window.clearTimeout(timer.current);
      setToast({ message, tone });
      timer.current = window.setTimeout(() => {
        setToast(null);
        timer.current = null;
      }, duration);
    },
    [duration],
  );

  useEffect(
    () => () => {
      if (timer.current !== null) window.clearTimeout(timer.current);
    },
    [],
  );

  return {
    show,
    node: toast ? (
      <div
        className={toast.tone === "error" ? "toast toast-error" : "toast"}
        role="status"
        aria-live="polite"
      >
        {toast.message}
      </div>
    ) : null,
  };
}
