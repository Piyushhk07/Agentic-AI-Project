import { AlertCircle, Inbox, RefreshCw } from 'lucide-react';

export interface LoadingSkeletonProps {
  rows?: number;
}

export function LoadingSkeleton({ rows = 4 }: LoadingSkeletonProps): JSX.Element {
  return (
    <div className="space-y-2.5" aria-busy="true" aria-label="Loading">
      {Array.from({ length: rows }).map((_, idx) => (
        <div
          key={idx}
          className="h-9 w-full animate-pulse rounded border border-zinc-800/80 bg-zinc-900/60"
        />
      ))}
    </div>
  );
}

export interface ErrorBannerProps {
  message: string;
  onRetry?: () => void;
}

export function ErrorBanner({ message, onRetry }: ErrorBannerProps): JSX.Element {
  return (
    <div
      role="alert"
      className="flex items-center justify-between gap-3 rounded-md border border-rose-500/30 bg-rose-500/10 px-4 py-3 text-xs text-rose-300"
    >
      <div className="flex items-center gap-2">
        <AlertCircle className="h-4 w-4 shrink-0 text-rose-400" aria-hidden="true" />
        <span>{message}</span>
      </div>
      {onRetry ? (
        <button
          type="button"
          onClick={onRetry}
          className="inline-flex items-center gap-1 rounded border border-rose-500/40 px-2.5 py-1 text-xs font-medium text-rose-200 hover:bg-rose-500/20"
        >
          <RefreshCw className="h-3 w-3" />
          Retry
        </button>
      ) : null}
    </div>
  );
}

export interface EmptyStateProps {
  title: string;
  description: string;
}

export function EmptyState({ title, description }: EmptyStateProps): JSX.Element {
  return (
    <div className="flex flex-col items-center justify-center rounded-md border border-dashed border-zinc-800 bg-zinc-900/30 px-6 py-10 text-center">
      <Inbox className="h-7 w-7 text-zinc-500" aria-hidden="true" />
      <p className="mt-2 text-sm font-medium text-zinc-300">{title}</p>
      <p className="mt-1 max-w-md text-xs text-zinc-500">{description}</p>
    </div>
  );
}

