import { useEffect, useState } from 'react';
import { dashboardApi } from '../api/dashboard';
import { ApiError } from '../api/client';
import { EmptyState, ErrorBanner, LoadingSkeleton } from '../components/ui/DataState';
import { StatusBadge } from '../components/ui/StatusBadge';
import type {
  ExecutionCountsResponse,
  LatencyPercentilesResponse,
  PlatformOverviewResponse,
  RecoveryExecutionHealthResponse,
  ShadowPredictionOverviewResponse,
} from '../types/api';

export interface OverviewPageProps {
  refreshTick: number;
}

interface OverviewState {
  overview: PlatformOverviewResponse | null;
  counts: ExecutionCountsResponse | null;
  latency: LatencyPercentilesResponse | null;
  shadow: ShadowPredictionOverviewResponse | null;
  recoveryHealth: RecoveryExecutionHealthResponse | null;
}

export function OverviewPage({ refreshTick }: OverviewPageProps): JSX.Element {
  const [data, setData] = useState<OverviewState>({
    overview: null,
    counts: null,
    latency: null,
    shadow: null,
    recoveryHealth: null,
  });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(null);

    Promise.all([
      dashboardApi.getPlatformOverview(controller.signal),
      dashboardApi.getExecutionCounts(controller.signal),
      dashboardApi.getLatencyPercentiles(controller.signal),
      dashboardApi.getShadowOverview(controller.signal),
      dashboardApi.getRecoveryExecutionHealth(controller.signal),
    ])
      .then(([overview, counts, latency, shadow, recoveryHealth]) => {
        setData({ overview, counts, latency, shadow, recoveryHealth });
      })
      .catch((err: unknown) => {
        if (err instanceof DOMException && err.name === 'AbortError') return;
        setError(err instanceof ApiError ? err.detail : 'Failed to load overview metrics');
      })
      .finally(() => setLoading(false));

    return () => controller.abort();
  }, [refreshTick]);

  if (loading && !data.overview) {
    return <LoadingSkeleton rows={6} />;
  }

  if (error) {
    return <ErrorBanner message={error} />;
  }

  const { overview, counts, latency, shadow, recoveryHealth } = data;
  if (!overview || !counts || !recoveryHealth) {
    return (
      <EmptyState
        title="No platform metrics available"
        description="Run a simulated agent execution or check backend connectivity."
      />
    );
  }

  const totalExecs = Math.max(counts.total, 1);
  const successPct = Math.round((counts.succeeded / totalExecs) * 100);
  const failPct = Math.round(((counts.failed + counts.timeout) / totalExecs) * 100);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="text-lg font-semibold text-zinc-100">Operations Overview</h1>
          <p className="text-xs text-zinc-400">
            Live metrics from PostgreSQL observability, shadow prediction, and recovery ledger APIs.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <StatusBadge
            value={recoveryHealth.mutation_ledger_healthy ? 'ledger_healthy' : 'ledger_degraded'}
            tone={recoveryHealth.mutation_ledger_healthy ? 'green' : 'red'}
          />
          <StatusBadge
            value={recoveryHealth.execution_enabled ? 'exec_enabled' : 'exec_disabled'}
            tone={recoveryHealth.execution_enabled ? 'amber' : 'grey'}
          />
        </div>
      </div>

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <div className="rounded-md border border-zinc-800 bg-zinc-900/60 p-4">
          <p className="text-xs text-zinc-400">Total Executions</p>
          <p className="mt-1 font-mono text-2xl font-semibold text-zinc-100">
            {overview.total_executions}
          </p>
          <p className="mt-1 text-[11px] text-zinc-500">
            {overview.succeeded_executions} succeeded · {overview.failed_executions} failed
          </p>
        </div>
        <div className="rounded-md border border-zinc-800 bg-zinc-900/60 p-4">
          <p className="text-xs text-zinc-400">Shadow Predictions</p>
          <p className="mt-1 font-mono text-2xl font-semibold text-zinc-100">
            {shadow?.total_predictions ?? overview.total_predictions}
          </p>
          <p className="mt-1 text-[11px] text-zinc-500">
            {shadow?.alert_count ?? 0} alerts (threshold {shadow?.threshold ?? 0.58})
          </p>
        </div>
        <div className="rounded-md border border-zinc-800 bg-zinc-900/60 p-4">
          <p className="text-xs text-zinc-400">RCA Reports</p>
          <p className="mt-1 font-mono text-2xl font-semibold text-zinc-100">
            {overview.total_rca_reports}
          </p>
          <p className="mt-1 text-[11px] text-zinc-500">
            {overview.total_telemetry_events} telemetry events
          </p>
        </div>
        <div className="rounded-md border border-zinc-800 bg-zinc-900/60 p-4">
          <p className="text-xs text-zinc-400">Recovery Workflows</p>
          <p className="mt-1 font-mono text-2xl font-semibold text-zinc-100">
            {overview.total_recovery_actions}
          </p>
          <p className="mt-1 text-[11px] text-zinc-500">
            {recoveryHealth.successful_workflows} verified · {recoveryHealth.failed_workflows} failed
          </p>
        </div>
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <section className="rounded-md border border-zinc-800 bg-zinc-900/40 p-4">
          <h2 className="text-sm font-medium text-zinc-200">Execution Outcomes Breakdown</h2>
          <div className="mt-4 space-y-3">
            <div>
              <div className="flex justify-between text-xs text-zinc-400">
                <span>Succeeded ({counts.succeeded})</span>
                <span className="font-mono">{successPct}%</span>
              </div>
              <div className="mt-1 h-2 w-full overflow-hidden rounded bg-zinc-800">
                <div className="h-full bg-emerald-500" style={{ width: `${successPct}%` }} />
              </div>
            </div>
            <div>
              <div className="flex justify-between text-xs text-zinc-400">
                <span>Failed + Timeout ({counts.failed + counts.timeout})</span>
                <span className="font-mono">{failPct}%</span>
              </div>
              <div className="mt-1 h-2 w-full overflow-hidden rounded bg-zinc-800">
                <div className="h-full bg-rose-500" style={{ width: `${failPct}%` }} />
              </div>
            </div>
            <div className="grid grid-cols-3 gap-2 pt-2 text-xs text-zinc-400">
              <div>Running: <span className="font-mono text-sky-400">{counts.running}</span></div>
              <div>Pending: <span className="font-mono text-amber-400">{counts.pending}</span></div>
              <div>Cancelled: <span className="font-mono text-zinc-300">{counts.cancelled}</span></div>
            </div>
          </div>
        </section>

        <section className="rounded-md border border-zinc-800 bg-zinc-900/40 p-4">
          <h2 className="text-sm font-medium text-zinc-200">Latency Percentiles &amp; Mutation Ledger</h2>
          <div className="mt-4 grid grid-cols-2 gap-3 text-xs">
            <div className="rounded border border-zinc-800 bg-zinc-950/60 p-3">
              <p className="text-zinc-500">p50 / p95 / p99 Latency</p>
              <p className="mt-1 font-mono text-sm text-zinc-200">
                {latency?.p50_ms ?? '—'}ms / {latency?.p95_ms ?? '—'}ms / {latency?.p99_ms ?? '—'}ms
              </p>
            </div>
            <div className="rounded border border-zinc-800 bg-zinc-950/60 p-3">
              <p className="text-zinc-500">Mutation Ledger</p>
              <p className="mt-1 font-mono text-sm text-zinc-200">
                {recoveryHealth.total_mutations} total ({recoveryHealth.committed_mutations} committed,{' '}
                {recoveryHealth.reversed_mutations} reversed)
              </p>
            </div>
            <div className="rounded border border-zinc-800 bg-zinc-950/60 p-3">
              <p className="text-zinc-500">Reconciliation Backlog</p>
              <p className="mt-1 font-mono text-sm text-zinc-200">
                {recoveryHealth.reconciliation_backlog} pending
              </p>
            </div>
            <div className="rounded border border-zinc-800 bg-zinc-950/60 p-3">
              <p className="text-zinc-500">Autonomous Execution</p>
              <p className="mt-1 font-mono text-sm text-zinc-200">
                {recoveryHealth.autonomous_execution_enabled ? 'ENABLED' : 'DISABLED (Policy)'}
              </p>
            </div>
          </div>
        </section>
      </div>
    </div>
  );
}

