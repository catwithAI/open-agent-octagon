import { type ReactNode } from "react";

export function LoadingState({ label = "正在加载…" }: { label?: string }) {
  return (
    <div className="card loading-card" role="status">
      <span className="spinner spinner-lg" aria-hidden="true" />
      <span className="card-sub">{label}</span>
    </div>
  );
}

export function ErrorState({
  message,
  onRetry,
}: {
  message: string;
  onRetry?: () => void;
}) {
  return (
    <div className="card" role="alert">
      <div className="card-title" style={{ color: "var(--red)" }}>
        加载失败
      </div>
      <p className="card-sub" style={{ marginTop: 6 }}>
        {message}
      </p>
      {onRetry ? (
        <button
          className="btn btn-sm"
          type="button"
          style={{ marginTop: 12 }}
          onClick={onRetry}
        >
          重新加载
        </button>
      ) : null}
    </div>
  );
}

export function EmptyState({
  title,
  description,
  action,
}: {
  title: string;
  description: string;
  action?: ReactNode;
}) {
  return (
    <div className="empty-state">
      <div className="empty-icon" aria-hidden="true">
        ◎
      </div>
      <div className="empty-title">{title}</div>
      <p className="empty-desc">{description}</p>
      {action ? <div className="empty-action">{action}</div> : null}
    </div>
  );
}
