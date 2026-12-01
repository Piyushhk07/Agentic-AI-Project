import { useEffect, useState } from 'react';
import { RotateCcw } from 'lucide-react';
import { dashboardApi } from '../api/dashboard';
import { ApiError } from '../api/client';
import { ConfirmDialog } from '../components/ui/ConfirmDialog';
import { EmptyState, ErrorBanner, LoadingSkeleton } from '../components/ui/DataState';
import { StatusBadge } from '../components/ui/StatusBadge';
import type {
  RecoveryActionDetailResponse,
  RecoveryActionExecutionResponse,
} from '../types/api';

export interface ExecutionHistoryPageProps {
  refreshTick: number;
  permissions: string[];
  onNotify: (msg: string) => void;
}

export function ExecutionHistoryPage({
  refreshTick,
  permissions,
  onNotify,
}: ExecutionHistoryPageProps): JSX.Element {
  const [items, setItems] = useState<RecoveryActionExecutionResponse[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<RecoveryActionDetailResponse | null>(null);
  const [rollbackReason, setRollbackReason] = useState('Operator requested state restoration');
  const [confirmRollback, setConfirmRollback] = useState(false);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [localTick, setLocalTick] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    dashboardApi
      .listRecoveryExecutions({ limit: 50 }, controller.signal)
      .then((res) => setItems(res.items))
      .catch((err: unknown) => {
        if (err instanceof DOMException && err.name === 'AbortError') return;
        setError(err instanceof ApiError ? err.detail : 'Failed to load recovery execution history');
      })
      .finally(() => setLoading(false));

    return () => controller.abort();
  }, [refreshTick, localTick]);

  useEffect(() => {
    if (!selectedId) {
      setDetail(null);
      return;
    }
    const controller = new AbortController();
    dashboardApi
      .getRecoveryExecutionDetail(selectedId, controller.signal)
      .then(setDetail)
      .catch((err: unknown) => {
        if (err instanceof DOMException && err.name === 'AbortError') return;
        onNotify(err instanceof ApiError ? err.detail : 'Failed to load execution detail');
      });
    return () => controller.abort();
  }, [selectedId, localTick, onNotify]);

  const handleReconcile = async (actionId: string): Promise<void> => {
    setBusy(true);
    try {
      const res = await dashboardApi.reconcileExecution(actionId);
      onNotify(`Reconciliation result: ${res.reconciliation_status}`);
      setLocalTick((t) => t + 1);
    } catch (err) {
      onNotify(err instanceof ApiError ? err.detail : 'Reconciliation failed');
    } finally {
      setBusy(false);
    }
  };

  const handleApproveAndRollback = async (): Promise<void> => {
    if (!detail) return;
    setBusy(true);
    try {
      await dashboardApi.approveRollback(detail.action_id, rollbackReason);
      const res = await dashboardApi.rollbackExecution(
        detail.action_id,
        rollbackReason,
      );
      onNotify(`Rollback finished: ${res.status} (${res.rollback_status ?? ''})`);
      setConfirmRollback(false);
      setLocalTick((t) => t + 1);
    } catch (err) {
      onNotify(err instanceof ApiError ? err.detail : 'Rollback failed or blocked');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-lg font-semibold text-zinc-100">Execution History &amp; Verification</h1>
        <p className="text-xs text-zinc-400">
          Inspect recovery attempts, verification outcomes, reconciliation, and authorized rollback.
        </p>
      </div>

      {loading ? (
        <LoadingSkeleton rows={5} />
      ) : error ? (
        <ErrorBanner message={error} />
      ) : items.length === 0 ? (
        <EmptyState
          title="No recovery executions recorded"
          description="Approve and execute a recovery proposal in the Recovery Center."
        />
      ) : (
        <div className="overflow-x-auto rounded-md border border-zinc-800">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-zinc-800 bg-zinc-900/80 text-zinc-400">
              <tr>
                <th className="px-3 py-2.5">Action ID</th>
                <th className="px-3 py-2.5">Strategy</th>
                <th className="px-3 py-2.5">Attempt</th>
                <th className="px-3 py-2.5">Status</th>
                <th className="px-3 py-2.5">Verification</th>
                <th className="px-3 py-2.5">Rollback</th>
                <th className="px-3 py-2.5">State Ver</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-800/70">
              {items.map((a) => (
                <tr
                  key={a.action_id}
                  onClick={() => setSelectedId(a.action_id)}
                  className={`cursor-pointer hover:bg-zinc-900/60 ${
                    selectedId === a.action_id ? 'bg-sky-500/10' : ''
                  }`}
                >
                  <td className="px-3 py-2 font-mono text-zinc-200">
                    {a.action_id.slice(0, 8)}...
                  </td>
                  <td className="px-3 py-2 font-mono text-zinc-300">{a.strategy_type}</td>
                  <td className="px-3 py-2 font-mono text-zinc-300">
                    {a.attempt_number}/{a.max_attempts}
                  </td>
                  <td className="px-3 py-2">
                    <StatusBadge value={a.status} />
                  </td>
                  <td className="px-3 py-2">
                    <StatusBadge value={a.verification_status ?? 'not_applicable'} />
                  </td>
                  <td className="px-3 py-2">
                    <StatusBadge value={a.rollback_status ?? 'not_requested'} />
                  </td>
                  <td className="px-3 py-2 font-mono text-zinc-400">
                    {a.pre_state_version ?? '—'} &rarr; {a.post_state_version ?? '—'}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {detail ? (
        <section className="rounded-md border border-zinc-800 bg-zinc-900/50 p-4 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold text-zinc-100">
                Action <span className="font-mono">{detail.action_id}</span>
              </h2>
              <p className="font-mono text-xs text-zinc-400">
                Proposal {detail.proposal_id ?? '—'} (v{detail.proposal_version ?? '—'}) ·
                Reconciliation: {detail.reconciliation_status ?? 'none'}
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              {permissions.includes('recovery.reconcile') ? (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void handleReconcile(detail.action_id)}
                  className="rounded border border-zinc-700 bg-zinc-800 px-3 py-1.5 text-xs font-medium text-zinc-200 hover:bg-zinc-700"
                >
                  Reconcile State
                </button>
              ) : null}
              {detail.status === 'succeeded' &&
              detail.rollback_status !== 'unsupported' &&
              permissions.includes('recovery.rollback') ? (
                <>
                  <input
                    type="text"
                    aria-label="Rollback reason"
                    value={rollbackReason}
                    onChange={(e) => setRollbackReason(e.target.value)}
                    className="rounded border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 text-xs text-zinc-200"
                    placeholder="Rollback reason..."
                  />
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => setConfirmRollback(true)}
                    className="inline-flex items-center gap-1 rounded bg-amber-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-amber-500"
                  >
                    <RotateCcw className="h-3.5 w-3.5" />
                    Approve &amp; Rollback
                  </button>
                </>
              ) : null}
            </div>
          </div>

          <div className="grid gap-3 md:grid-cols-2 text-xs">
            <div className="rounded border border-zinc-800 bg-zinc-950/60 p-3 space-y-1">
              <p className="font-medium text-zinc-300">Verification Panel</p>
              <p className="text-zinc-400">
                Status: <StatusBadge value={detail.verification_status ?? 'not_applicable'} />
              </p>
              {detail.verification_details ? (
                <pre className="mt-2 max-h-36 overflow-auto rounded bg-zinc-900 p-2 font-mono text-[11px] text-zinc-300">
                  {JSON.stringify(detail.verification_details, null, 2)}
                </pre>
              ) : null}
            </div>
            <div className="rounded border border-zinc-800 bg-zinc-950/60 p-3 space-y-1">
              <p className="font-medium text-zinc-300">
                Audit Events ({detail.audit_history.length})
              </p>
              <ul className="mt-2 max-h-36 space-y-1 overflow-y-auto font-mono text-[11px] text-zinc-400">
                {detail.audit_history.map((ev, i) => (
                  <li key={i}>
                    [{ev.action}] {ev.actor}: {ev.previous_status ?? '?'} &rarr;{' '}
                    {ev.new_status ?? '?'} ({ev.reason ?? ''})
                  </li>
                ))}
              </ul>
            </div>
          </div>
        </section>
      ) : null}

      <ConfirmDialog
        open={confirmRollback}
        title="Authorize & Execute Simulator Rollback"
        description={`Creates a separate rollback approval for action ${detail?.action_id ?? ''} and restores state v${detail?.pre_state_version ?? '?'} if state has not drifted past v${detail?.post_state_version ?? '?'}.`}
        confirmLabel="Approve & Rollback"
        danger
        busy={busy}
        onConfirm={() => void handleApproveAndRollback()}
        onCancel={() => setConfirmRollback(false)}
      />
    </div>
  );
}
