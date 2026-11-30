import { useEffect, useId, useRef, useState } from "react";
import { ErrorBox, useCopy } from "./common";

export interface ConfirmModalProps {
  open: boolean;
  title: string;
  message: string;
  confirmLabel?: string;
  cancelLabel?: string;
  danger?: boolean;
  busy?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}

export function ConfirmModal({
  open,
  title,
  message,
  confirmLabel,
  cancelLabel,
  danger = false,
  busy = false,
  onConfirm,
  onCancel,
}: ConfirmModalProps) {
  const c = useCopy();
  const titleId = useId();
  const confirmRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!open) return;
    confirmRef.current?.focus();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !busy) {
        event.preventDefault();
        onCancel();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, busy, onCancel]);

  if (!open) return null;

  return (
    <div
      className="se-modal-backdrop"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && !busy) onCancel();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        className="se-modal"
      >
        <h2 id={titleId}>{title}</h2>
        <p>{message}</p>
        <form
          onSubmit={(event) => {
            event.preventDefault();
            if (!busy) onConfirm();
          }}
        >
          <div className="se-modal-actions">
            <button type="button" disabled={busy} onClick={onCancel}>
              {cancelLabel ?? c("取消", "Cancel")}
            </button>
            <button
              ref={confirmRef}
              type="submit"
              disabled={busy}
              className={danger ? "se-danger" : "primary"}
            >
              {confirmLabel ?? c("确认", "Confirm")}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}

export interface PromptModalProps {
  open: boolean;
  title: string;
  message?: string;
  label: string;
  defaultValue?: string;
  placeholder?: string;
  confirmLabel?: string;
  cancelLabel?: string;
  busy?: boolean;
  error?: unknown;
  validate?: (value: string) => string | null;
  onConfirm: (value: string) => void;
  onCancel: () => void;
}

export function PromptModal({
  open,
  title,
  message,
  label,
  defaultValue = "",
  placeholder,
  confirmLabel,
  cancelLabel,
  busy = false,
  error,
  validate,
  onConfirm,
  onCancel,
}: PromptModalProps) {
  const c = useCopy();
  const titleId = useId();
  const inputId = useId();
  const inputRef = useRef<HTMLInputElement>(null);
  const [value, setValue] = useState(defaultValue);
  const [validationError, setValidationError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setValue(defaultValue);
    setValidationError(null);
    const frame = requestAnimationFrame(() => {
      inputRef.current?.focus();
      inputRef.current?.select();
    });
    return () => cancelAnimationFrame(frame);
  }, [open, defaultValue]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !busy) {
        event.preventDefault();
        onCancel();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, busy, onCancel]);

  if (!open) return null;

  const handleSubmit = (event: React.FormEvent) => {
    event.preventDefault();
    if (busy) return;
    const err = validate ? validate(value) : null;
    if (err) {
      setValidationError(err);
      return;
    }
    setValidationError(null);
    onConfirm(value);
  };

  return (
    <div
      className="se-modal-backdrop"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && !busy) onCancel();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        className="se-modal"
      >
        <h2 id={titleId}>{title}</h2>
        {message && <p>{message}</p>}
        <form onSubmit={handleSubmit}>
          <label htmlFor={inputId}>
            {label}
            <input
              ref={inputRef}
              id={inputId}
              type="text"
              value={value}
              placeholder={placeholder}
              disabled={busy}
              onChange={(event) => {
                setValue(event.target.value);
                if (validationError) setValidationError(null);
              }}
            />
          </label>
          {validationError && (
            <div role="alert" className="se-error">
              {validationError}
            </div>
          )}
          <ErrorBox error={error} />
          <div className="se-modal-actions">
            <button type="button" disabled={busy} onClick={onCancel}>
              {cancelLabel ?? c("取消", "Cancel")}
            </button>
            <button type="submit" disabled={busy} className="primary">
              {confirmLabel ?? c("确认", "Confirm")}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
