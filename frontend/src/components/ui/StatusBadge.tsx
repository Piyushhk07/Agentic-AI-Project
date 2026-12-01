import type { ReactNode } from 'react';
import { AlertTriangle, CheckCircle2, Clock, Info, XCircle } from 'lucide-react';

export type StatusTone = 'green' | 'red' | 'amber' | 'blue' | 'grey';

const TONE_MAP: Record<string, StatusTone> = {
  succeeded: 'green',
  verified_success: 'green',
  approved: 'green',
  committed: 'green',
  healthy: 'green',
  completed: 'green',
  rolled_back: 'blue',
  running: 'blue',
  processing: 'blue',
  reversed: 'blue',
  pending: 'amber',
  pending_approval: 'amber',
  queued: 'amber',
  provisional: 'amber',
  HIGH: 'amber',
  MEDIUM: 'amber',
  inconclusive: 'amber',
  failed: 'red',
  verified_failure: 'red',
  rejected: 'red',
  blocked: 'red',
  CRITICAL: 'red',
  timeout: 'red',
  timed_out: 'red',
  rollback_failed: 'red',
  requires_manual_intervention: 'red',
  LOW: 'green',
};

const TONE_CLASSES: Record<StatusTone, string> = {
  green: 'border-emerald-500/30 bg-emerald-500/10 text-emerald-400',
  red: 'border-rose-500/30 bg-rose-500/10 text-rose-400',
  amber: 'border-amber-500/30 bg-amber-500/10 text-amber-400',
  blue: 'border-sky-500/30 bg-sky-500/10 text-sky-400',
  grey: 'border-zinc-600/40 bg-zinc-500/10 text-zinc-400',
};

function toneIcon(tone: StatusTone): ReactNode {
  switch (tone) {
    case 'green':
      return <CheckCircle2 className="h-3 w-3 shrink-0" aria-hidden="true" />;
    case 'red':
      return <XCircle className="h-3 w-3 shrink-0" aria-hidden="true" />;
    case 'amber':
      return <AlertTriangle className="h-3 w-3 shrink-0" aria-hidden="true" />;
    case 'blue':
      return <Info className="h-3 w-3 shrink-0" aria-hidden="true" />;
    default:
      return <Clock className="h-3 w-3 shrink-0" aria-hidden="true" />;
  }
}

export interface StatusBadgeProps {
  value: string | null | undefined;
  tone?: StatusTone;
}

export function StatusBadge({ value, tone }: StatusBadgeProps): JSX.Element {
  const label = value ?? 'unknown';
  const resolvedTone = tone ?? TONE_MAP[label] ?? 'grey';
  return (
    <span
      className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 font-mono text-xs font-medium ${TONE_CLASSES[resolvedTone]}`}
    >
      {toneIcon(resolvedTone)}
      <span>{label}</span>
    </span>
  );
}

