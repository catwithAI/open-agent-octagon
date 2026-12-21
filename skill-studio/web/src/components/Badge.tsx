import { type ReactNode } from "react";

export type BadgeTone = "green" | "amber" | "red" | "blue" | "purple" | "muted";

const TONE_CLASS: Record<BadgeTone, string> = {
  green: "badge badge-green",
  amber: "badge badge-amber",
  red: "badge badge-red",
  blue: "badge badge-blue",
  purple: "badge badge-purple",
  muted: "badge badge-muted",
};

export function Badge({
  tone = "muted",
  children,
  className = "",
}: {
  tone?: BadgeTone;
  children: ReactNode;
  className?: string;
}) {
  return <span className={`${TONE_CLASS[tone]} ${className}`.trim()}>{children}</span>;
}

export function passTone(passRate: number | null | undefined): BadgeTone {
  if (passRate === null || passRate === undefined) return "muted";
  if (passRate >= 1) return "green";
  if (passRate <= 0) return "red";
  return "amber";
}

export function decisionTone(decision: string | null | undefined): BadgeTone {
  switch (decision) {
    case "pass":
      return "green";
    case "warn":
      return "amber";
    case "block":
      return "red";
    case "infra_error":
      return "muted";
    default:
      return "muted";
  }
}