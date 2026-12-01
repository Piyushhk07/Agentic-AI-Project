import { useEffect, useState } from 'react';
import { dashboardApi } from '../api/dashboard';
import { ApiError } from '../api/client';
import { ErrorBanner, LoadingSkeleton } from '../components/ui/DataState';
import { StatusBadge } from '../components/ui/StatusBadge';
import type {
  InfrastructureHealthResponse,
  RcaHealthResponse,
  RecoveryExecutionHealthResponse,
  ShadowPredictionHealthResponse,
} from '../types/api';

export interface SystemHealthPageProps {
  refreshTick: number;
}

interface HealthState {
  infra: InfrastructureHealthResponse | null;
  shadow: ShadowPredictionHealthResponse | null;
  rca: RcaHealthResponse | null;
  recovery: RecoveryExecutionHealthResponse | null;
}

export function SystemHealthPage({ refreshTick }: SystemHealthPageProps): JSX.Element {
  const [state, setState] = useState<HealthState>({
    infra: null,
    shadow: null,
    rca: null,
    recovery: null,
  });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    Promise.all([
      dashboardApi.getInfrastructureHealth(controller.signal),
      dashboardApi.getShadowHealth(controller.signal),
      dashboardApi.getRcaHealth(controller.signal),
      dashboardApi.getRecoveryExecutionHealth(controller.signal),
    ])
      .then(([infra, shadow, rca, recovery]) => setState({ infra, shadow, rca, recovery }))
      .catch((err: unknown) => {
        if (err instanceof DOMException && err.name === 'AbortError') return;
        setError(err instanceof ApiError ? err.detail : 'Failed to load system health');
      })
      .finally(() => setLoading(false));

    return () => controller.abort();
  }, [refreshTick]);

  if (loading && !state.recovery) return <LoadingSkeleton rows={5} />;
  if (error) return <ErrorBanner message={error} />;

  const { infra, shadow, rca, recovery } = state;

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-lg font-semibold text-zinc-100">System Health &amp; Kill Switch</h1>
        <p className="text-xs text-zinc-400">
          Real-time backend infrastructure, worker queues, and read-only execution kill-switch state.
        </p>
      </div>

      {recovery ? (
        <section className="rounded-md border border-zinc-800 bg-zinc-900/60 p-4">
          <h2 className="text-sm font-semibold text-zinc-100">
            Execution Kill Switch (Read-Only Backend Configuration)
          </h2>
          <p className="mt-1 text-xs text-zinc-400">
            Controlled exclusively by backend environment settings; cannot be overridden by the UI.
          </p>
          <div className="mt-3 grid gap-3 sm:grid-cols-3 text-xs">
            <div className="rounded border border-zinc-800 bg-zinc-950/70 p-3">
              <p className="font-mono text-zinc-400">recovery_execution_enabled</p>
              <div className="mt-1.5">
                <StatusBadge
                  value={recovery.execution_enabled ? 'ENABLED (SIMULATOR)' : 'DISABLED'}
                  tone={recovery.execution_enabled ? 'amber' : 'grey'}
                />
              </div>
            </div>
            <div className="rounded border border-zinc-800 bg-zinc-950/70 p-3">
              <p className="font-mono text-zinc-400">dry_run_enabled</p>
              <div className="mt-1.5">
                <StatusBadge
                  value={recovery.dry_run_enabled ? 'ENABLED' : 'DISABLED'}
                  tone={recovery.dry_run_enabled ? 'green' : 'grey'}
                />
              </div>
            </div>
            <div className="rounded border border-zinc-800 bg-zinc-950/70 p-3">
              <p className="font-mono text-zinc-400">autonomous_execution_enabled</p>
              <div className="mt-1.5">
                <StatusBadge
                  value={recovery.autonomous_execution_enabled ? 'ENABLED' : 'DISABLED'}
                  tone={recovery.autonomous_execution_enabled ? 'red' : 'green'}
                />
              </div>
            </div>
          </div>
        </section>
      ) : null}

      <div className="grid gap-4 md:grid-cols-2">
        <section className="rounded-md border border-zinc-800 bg-zinc-900/40 p-4 space-y-2 text-xs">
          <h2 className="text-sm font-medium text-zinc-200">Core Infrastructure &amp; Workers</h2>
          <div className="flex justify-between">
            <span className="text-zinc-400">PostgreSQL</span>
            <StatusBadge
              value={infra?.postgres_healthy ? 'healthy' : 'unhealthy'}
              tone={infra?.postgres_healthy ? 'green' : 'red'}
            />
          </div>
          <div className="flex justify-between">
            <span className="text-zinc-400">Redis Streams</span>
            <StatusBadge
              value={infra?.redis_healthy ? 'healthy' : 'unhealthy'}
              tone={infra?.redis_healthy ? 'green' : 'red'}
            />
          </div>
          <div className="flex justify-between">
            <span className="text-zinc-400">Shadow Prediction Worker</span>
            <StatusBadge
              value={shadow?.worker_healthy ? 'healthy' : 'unhealthy'}
              tone={shadow?.worker_healthy ? 'green' : 'red'}
            />
          </div>
          <div className="flex justify-between">
            <span className="text-zinc-400">RCA Stream Worker</span>
            <StatusBadge
              value={rca?.worker_healthy ? 'healthy' : 'unhealthy'}
              tone={rca?.worker_healthy ? 'green' : 'red'}
            />
          </div>
          <div className="flex justify-between">
            <span className="text-zinc-400">Redis Pending (Telemetry / Shadow / RCA)</span>
            <span className="font-mono text-zinc-200">
              {infra?.pending_messages ?? 0} / {shadow?.pending_messages ?? 0} /{' '}
              {rca?.pending_messages ?? 0}
            </span>
          </div>
        </section>

        {recovery ? (
          <section className="rounded-md border border-zinc-800 bg-zinc-900/40 p-4 space-y-2 text-xs">
            <h2 className="text-sm font-medium text-zinc-200">Recovery &amp; Mutation Ledger Health</h2>
            <div className="flex justify-between">
              <span className="text-zinc-400">Persistent Simulator State</span>
              <StatusBadge
                value={recovery.persistent_state_healthy ? 'healthy' : 'unhealthy'}
                tone={recovery.persistent_state_healthy ? 'green' : 'red'}
              />
            </div>
            <div className="flex justify-between">
              <span className="text-zinc-400">Mutation Ledger</span>
              <StatusBadge
                value={recovery.mutation_ledger_healthy ? 'healthy' : 'unhealthy'}
                tone={recovery.mutation_ledger_healthy ? 'green' : 'red'}
              />
            </div>
            <div className="flex justify-between">
              <span className="text-zinc-400">Active / Queued / Interrupted</span>
              <span className="font-mono text-zinc-200">
                {recovery.active_executions} / {recovery.queued_executions} /{' '}
                {recovery.interrupted_executions}
              </span>
            </div>
            <div className="flex justify-between">
              <span className="text-zinc-400">Reconciliation Backlog</span>
              <span className="font-mono text-zinc-200">{recovery.reconciliation_backlog}</span>
            </div>
            <div className="flex justify-between">
              <span className="text-zinc-400">Verification Failures / Rollback Conflicts</span>
              <span className="font-mono text-zinc-200">
                {recovery.verification_failures} / {recovery.rollback_conflicts}
              </span>
            </div>
          </section>
        ) : null}
      </div>
    </div>
  );
}

