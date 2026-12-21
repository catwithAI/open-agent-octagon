import { type ReactNode } from "react";

export function LoadingState({ label = "正在加载…" }: { label?: string }) {
  return (
    <div className="card" role="status">
      <div className="card-sub">{label}</div>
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
        <button className="btn btn-sm" type="button" style={{ marginTop: 12 }} onClick={onRetry}>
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
    <div className="card" style={{ textAlign: "center", padding: "32px 20px" }}>
      <div className="card-title" style={{ justifyContent: "center" }}>
        {title}
      </div>
      <p className="card-sub" style={{ marginTop: 6 }}>
        {description}
      </p>
      {action ? <div style={{ marginTop: 14 }}>{action}</div> : null}
    </div>
  );
}