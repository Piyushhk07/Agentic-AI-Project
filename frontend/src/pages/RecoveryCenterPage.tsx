import { useEffect, useState } from 'react';
import { AlertTriangle, Play, ShieldCheck, XCircle } from 'lucide-react';
import { dashboardApi } from '../api/dashboard';
import { ApiError } from '../api/client';
import { ConfirmDialog } from '../components/ui/ConfirmDialog';
import { EmptyState, ErrorBanner, LoadingSkeleton } from '../components/ui/DataState';
import { StatusBadge } from '../components/ui/StatusBadge';
import type {
  DryRunPlanResponse,
  RecoveryActionExecutionResponse,
  RecoveryExecutionHealthResponse,
  RecoveryProposalDetailResponse,
  RecoveryProposalResponse,
} from '../types/api';

export interface RecoveryCenterPageProps {
  refreshTick: number;
  permissions: string[];
  onNotify: (msg: string) => void;
  onExecuted: () => void;
}

type PendingAction = 'approve' | 'reject' | 'cancel' | 'execute' | null;

export function RecoveryCenterPage({
  refreshTick,
  permissions,
  onNotify,
  onExecuted,
}: RecoveryCenterPageProps): JSX.Element {
  const [items, setItems] = useState<RecoveryProposalResponse[]>([]);
  const [statusFilter, setStatusFilter] = useState('');
  const [riskFilter, setRiskFilter] = useState('');
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<RecoveryProposalDetailResponse | null>(null);
  const [execHealth, setExecHealth] = useState<RecoveryExecutionHealthResponse | null>(null);
  const [dryRunResult, setDryRunResult] = useState<DryRunPlanResponse | null>(null);
  const [execResult, setExecResult] = useState<RecoveryActionExecutionResponse | null>(null);
  const [decisionReason, setDecisionReason] = useState('Reviewed evidence and risk assessment');
  const [pendingAction, setPendingAction] = useState<PendingAction>(null);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [localTick, setLocalTick] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    Promise.all([
      dashboardApi.listProposals(
        {
          limit: 50,
          proposal_status: statusFilter || undefined,
          risk_level: riskFilter || undefined,
        },
        controller.signal,
      ),
      dashboardApi.getRecoveryExecutionHealth(controller.signal),
    ])
      .then(([res, health]) => {
        setItems(res.items);
        setExecHealth(health);
      })
      .catch((err: unknown) => {
        if (err instanceof DOMException && err.name === 'AbortError') return;
        setError(err instanceof ApiError ? err.detail : 'Failed to load recovery proposals');
      })
      .finally(() => setLoading(false));

    return () => controller.abort();
  }, [refreshTick, localTick, statusFilter, riskFilter]);

  useEffect(() => {
    if (!selectedId) {
      setDetail(null);
      return;
    }
    const controller = new AbortController();
    setDryRunResult(null);
    setExecResult(null);
    dashboardApi
      .getProposalDetail(selectedId, controller.signal)
      .then(setDetail)
      .catch((err: unknown) => {
        if (err instanceof DOMException && err.name === 'AbortError') return;
        onNotify(err instanceof ApiError ? err.detail : 'Failed to load proposal details');
      });
    return () => controller.abort();
  }, [selectedId, localTick, onNotify]);

  const handleDryRun = async (): Promise<void> => {
    if (!detail) return;
    setBusy(true);
    try {
      const res = await dashboardApi.dryRunProposal(detail.proposal_id);
      setDryRunResult(res);
      onNotify(`Dry-run completed (eligible=${String(res.eligible)}, non-executed)`);
    } catch (err) {
      onNotify(err instanceof ApiError ? err.detail : 'Dry-run failed');
    } finally {
      setBusy(false);
    }
  };

  const handleConfirm = async (): Promise<void> => {
    if (!detail || !pendingAction) return;
    setBusy(true);
    try {
      if (pendingAction === 'approve') {
        await dashboardApi.approveProposal(
          detail.proposal_id,
          detail.proposal_version,
          decisionReason,
        );
        onNotify(`Approved proposal v${detail.proposal_version}`);
      } else if (pendingAction === 'reject') {
        await dashboardApi.rejectProposal(
          detail.proposal_id,
          detail.proposal_version,
          decisionReason,
        );
        onNotify(`Rejected proposal v${detail.proposal_version}`);
      } else if (pendingAction === 'cancel') {
        await dashboardApi.cancelProposal(detail.proposal_id, detail.proposal_version);
        onNotify('Cancelled proposal');
      } else if (pendingAction === 'execute') {
        const idem = `ui-${detail.proposal_id}-v${detail.proposal_version}`;
        const res = await dashboardApi.executeProposal(detail.proposal_id, idem);
        setExecResult(res);
        onNotify(`Execution finished with status: ${res.status}`);
        onExecuted();
      }
      setPendingAction(null);
      setLocalTick((t) => t + 1);
    } catch (err) {
      onNotify(err instanceof ApiError ? err.detail : `Action '${pendingAction}' failed`);
    } finally {
      setBusy(false);
    }
  };

  const isCritical = detail?.risk_level === 'CRITICAL';
  const isHighRisk = detail?.risk_level === 'HIGH';
  const killSwitchEnabled = execHealth?.execution_enabled ?? false;
  const canExecute =
    detail !== null &&
    detail.proposal_status === 'approved' &&
    !isCritical &&
    killSwitchEnabled;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-semibold text-zinc-100">Recovery Center</h1>
          <p className="text-xs text-zinc-400">
            Review proposals, validate dry-run plans, and execute approved simulator-only recovery.
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <select
            aria-label="Filter by proposal status"
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
            className="rounded border border-zinc-700 bg-zinc-900 px-2.5 py-1.5 text-xs text-zinc-200"
          >
            <option value="">All Statuses</option>
            <option value="pending_approval">pending_approval</option>
            <option value="approved">approved</option>
            <option value="rejected">rejected</option>
            <option value="blocked">blocked</option>
            <option value="cancelled">cancelled</option>
            <option value="expired">expired</option>
            <option value="superseded">superseded</option>
          </select>
          <select
            aria-label="Filter by risk level"
            value={riskFilter}
            onChange={(e) => setRiskFilter(e.target.value)}
            className="rounded border border-zinc-700 bg-zinc-900 px-2.5 py-1.5 text-xs text-zinc-200"
          >
            <option value="">All Risk Levels</option>
            <option value="LOW">LOW</option>
            <option value="MEDIUM">MEDIUM</option>
            <option value="HIGH">HIGH</option>
            <option value="CRITICAL">CRITICAL</option>
          </select>
        </div>
      </div>

      {loading ? (
        <LoadingSkeleton rows={5} />
      ) : error ? (
        <ErrorBanner message={error} />
      ) : items.length === 0 ? (
        <EmptyState
          title="No recovery proposals found"
          description="Generate a recovery proposal from an RCA report or run the E2E Demo."
        />
      ) : (
        <div className="overflow-x-auto rounded-md border border-zinc-800">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-zinc-800 bg-zinc-900/80 text-zinc-400">
              <tr>
                <th className="px-3 py-2.5">Proposal ID</th>
                <th className="px-3 py-2.5">Strategy</th>
                <th className="px-3 py-2.5">Risk</th>
                <th className="px-3 py-2.5">Score</th>
                <th className="px-3 py-2.5">Status</th>
                <th className="px-3 py-2.5">Version</th>
                <th className="px-3 py-2.5">Created</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-800/70">
              {items.map((p) => (
                <tr
                  key={p.proposal_id}
                  onClick={() => setSelectedId(p.proposal_id)}
                  className={`cursor-pointer hover:bg-zinc-900/60 ${
                    selectedId === p.proposal_id ? 'bg-sky-500/10' : ''
                  }`}
                >
                  <td className="px-3 py-2 font-mono text-zinc-200">
                    {p.proposal_id.slice(0, 8)}...
                  </td>
                  <td className="px-3 py-2 font-mono text-zinc-300">{p.strategy_id}</td>
                  <td className="px-3 py-2">
                    <StatusBadge value={p.risk_level} />
                  </td>
                  <td className="px-3 py-2 font-mono text-zinc-300">{p.risk_score.toFixed(2)}</td>
                  <td className="px-3 py-2">
                    <StatusBadge value={p.proposal_status} />
                  </td>
                  <td className="px-3 py-2 font-mono text-zinc-300">v{p.proposal_version}</td>
                  <td className="px-3 py-2 text-zinc-400">
                    {new Date(p.created_at).toLocaleString()}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {detail ? (
        <section className="rounded-md border border-zinc-800 bg-zinc-900/50 p-4 space-y-4">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <h2 className="text-sm font-semibold text-zinc-100">
                {detail.strategy_name} (<span className="font-mono">{detail.strategy_id}</span>)
              </h2>
              <p className="font-mono text-xs text-zinc-400">
                Proposal {detail.proposal_id} · v{detail.proposal_version} · hash{' '}
                {detail.content_hash.slice(0, 12)}...
              </p>
            </div>
            <div className="flex items-center gap-2">
              <StatusBadge value={detail.risk_level} />
              <StatusBadge value={detail.proposal_status} />
            </div>
          </div>

          {isCritical ? (
            <div
              role="alert"
              className="flex items-center gap-2 rounded border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-300"
            >
              <XCircle className="h-4 w-4 shrink-0" />
              CRITICAL risk proposal is permanently blocked from simulator execution.
            </div>
          ) : isHighRisk ? (
            <div
              role="alert"
              className="flex items-center gap-2 rounded border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-300"
            >
              <AlertTriangle className="h-4 w-4 shrink-0" />
              HIGH risk proposal: carefully review side effects and preconditions before approving.
            </div>
          ) : null}

          <div className="grid gap-3 md:grid-cols-2 text-xs">
            <div className="rounded border border-zinc-800 bg-zinc-950/60 p-3 space-y-1">
              <p className="font-medium text-zinc-300">Reason &amp; Expected Benefit</p>
              <p className="text-zinc-400">{detail.reason}</p>
              <p className="text-emerald-400/90">Benefit: {detail.expected_benefit}</p>
              <p className="text-amber-400/90">Side effects: {detail.potential_side_effects}</p>
            </div>
            <div className="rounded border border-zinc-800 bg-zinc-950/60 p-3 space-y-1">
              <p className="font-medium text-zinc-300">Preconditions &amp; Safety Gate</p>
              <p className="font-mono text-zinc-400">
                Kill Switch ({killSwitchEnabled ? 'ENABLED' : 'DISABLED'}) · Autonomous: DISABLED
              </p>
              <ul className="list-disc pl-4 text-zinc-400">
                {detail.preconditions.map((pre, i) => (
                  <li key={i}>{pre}</li>
                ))}
              </ul>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2 border-t border-zinc-800 pt-3">
            <input
              type="text"
              aria-label="Reviewer decision reason"
              value={decisionReason}
              onChange={(e) => setDecisionReason(e.target.value)}
              className="min-w-[240px] flex-1 rounded border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 text-xs text-zinc-200"
              placeholder="Decision reason..."
            />

            {detail.proposal_status === 'pending_approval' &&
            !isCritical &&
            permissions.includes('recovery.proposals.approve') ? (
              <>
                <button
                  type="button"
                  onClick={() => setPendingAction('approve')}
                  className="inline-flex items-center gap-1 rounded bg-emerald-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-emerald-500"
                >
                  <ShieldCheck className="h-3.5 w-3.5" />
                  Approve
                </button>
                <button
                  type="button"
                  onClick={() => setPendingAction('reject')}
                  className="rounded bg-rose-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-rose-500"
                >
                  Reject
                </button>
                <button
                  type="button"
                  onClick={() => setPendingAction('cancel')}
                  className="rounded border border-zinc-700 bg-zinc-800 px-3 py-1.5 text-xs font-medium text-zinc-200 hover:bg-zinc-700"
                >
                  Cancel
                </button>
              </>
            ) : null}

            {permissions.includes('recovery.execute') ? (
              <>
                <button
                  type="button"
                  disabled={busy || detail.proposal_status !== 'approved'}
                  onClick={() => void handleDryRun()}
                  className="rounded border border-sky-500/40 bg-sky-500/15 px-3 py-1.5 text-xs font-medium text-sky-300 hover:bg-sky-500/25 disabled:opacity-40"
                >
                  Dry Run (Non-Executed)
                </button>

                <button
                  type="button"
                  disabled={busy || !canExecute}
                  onClick={() => setPendingAction('execute')}
                  className="inline-flex items-center gap-1 rounded bg-sky-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-sky-500 disabled:opacity-40"
                >
                  <Play className="h-3.5 w-3.5" />
                  Execute Simulator Recovery
                </button>
              </>
            ) : null}
          </div>

          {dryRunResult ? (
            <div className="rounded border border-sky-500/30 bg-sky-500/10 p-3 text-xs space-y-1">
              <p className="font-semibold text-sky-300">
                Dry-Run Plan (NON-EXECUTED · 0 Simulator Mutations)
              </p>
              <p className="text-zinc-300">
                Operation: {dryRunResult.planned_operation} · Eligible:{' '}
                <span className="font-mono">{String(dryRunResult.eligible)}</span> · Reversible:{' '}
                <span className="font-mono">{String(dryRunResult.reversible)}</span>
              </p>
              {dryRunResult.validation_errors.length > 0 ? (
                <p className="text-rose-300">
                  Validation errors: {dryRunResult.validation_errors.join('; ')}
                </p>
              ) : null}
            </div>
          ) : null}

          {execResult ? (
            <div className="rounded border border-emerald-500/30 bg-emerald-500/10 p-3 text-xs space-y-1">
              <p className="font-semibold text-emerald-300">
                Execution Recorded: {execResult.action_id}
              </p>
              <p className="font-mono text-zinc-300">
                Status: {execResult.status} · Verification: {execResult.verification_status} ·
                State: v{execResult.pre_state_version ?? '?'} &rarr; v
                {execResult.post_state_version ?? '?'}
              </p>
            </div>
          ) : null}
        </section>
      ) : null}

      <ConfirmDialog
        open={pendingAction !== null}
        title={`Confirm ${pendingAction ?? ''} on proposal v${detail?.proposal_version ?? ''}`}
        description={`Target proposal ${detail?.proposal_id ?? ''} (${detail?.strategy_id ?? ''}, risk=${detail?.risk_level ?? ''}). All actions are simulator-only and audit-logged.`}
        confirmLabel={`Confirm ${pendingAction ?? ''}`}
        danger={pendingAction === 'reject' || pendingAction === 'execute'}
        busy={busy}
        onConfirm={() => void handleConfirm()}
        onCancel={() => setPendingAction(null)}
      />
    </div>
  );
}

