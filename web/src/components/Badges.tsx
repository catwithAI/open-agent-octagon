import type { ReactNode } from 'react';
import { statusLabel, statusTone, verdictLabel, verdictTone } from '../lib/format';
import type { Tone } from '../lib/format';

export function Badge({
  tone = 'neutral',
  children,
  mono = false,
  title,
}: {
  tone?: Tone;
  children: ReactNode;
  mono?: boolean;
  title?: string;
}) {
  return (
    <span className={`badge badge-${tone}${mono ? ' mono' : ''}`} title={title}>
      {children}
    </span>
  );
}

export function StatusBadge({ status, title }: { status: string; title?: string }) {
  return (
    <Badge tone={statusTone(status)} title={title ?? status}>
      {statusLabel(status)}
    </Badge>
  );
}

export function VerdictBadge({ decision }: { decision?: string | null }) {
  return (
    <Badge tone={verdictTone(decision)} title={decision ?? 'unknown'}>
      {verdictLabel(decision)}
    </Badge>
  );
}

export function IntegrityBadge({ state }: { state?: string | null }) {
  const normalized = (state ?? '').toLowerCase();
  if (normalized === 'verified') return <Badge tone="ok">verified</Badge>;
  if (normalized === 'violated') return <Badge tone="block">violated</Badge>;
  return <Badge tone="neutral">not observed</Badge>;
}