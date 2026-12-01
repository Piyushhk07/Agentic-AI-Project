import { useEffect, useState } from 'react';
import { dashboardApi } from '../api/dashboard';
import { ApiError } from '../api/client';
import { EmptyState, ErrorBanner, LoadingSkeleton } from '../components/ui/DataState';
import { StatusBadge } from '../components/ui/StatusBadge';
import type { RcaReportResponse } from '../types/api';

export interface RcaPageProps {
  refreshTick: number;
  permissions: string[];
  onNotify: (msg: string) => void;
  onProposalCreated: () => void;
}

export function RcaPage({
  refreshTick,
  permissions,
  onNotify,
  onProposalCreated,
}: RcaPageProps): JSX.Element {
  const [items, setItems] = useState<RcaReportResponse[]>([]);
  const [analysisType, setAnalysisType] = useState('');
  const [rcaStatus, setRcaStatus] = useState('');
  const [severity, setSeverity] = useState('');
  const [selected, setSelected] = useState<RcaReportResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    dashboardApi
      .listRcaReports(
        {
          limit: 50,
          analysis_type: analysisType || undefined,
          rca_status: rcaStatus || undefined,
          severity: severity || undefined,
        },
        controller.signal,
      )
      .then((res) => setItems(res.items))
      .catch((err: unknown) => {
        if (err instanceof DOMException && err.name === 'AbortError') return;
        setError(err instanceof ApiError ? err.detail : 'Failed to load RCA reports');
      })
      .finally(() => setLoading(false));

    return () => controller.abort();
  }, [refreshTick, analysisType, rcaStatus, severity]);

  const handleGenerateProposal = async (reportId: string): Promise<void> => {
    try {
      const prop = await dashboardApi.createProposal(reportId);
      onNotify(`Created recovery proposal ${prop.proposal_id.slice(0, 8)} (${prop.strategy_id})`);
      onProposalCreated();
    } catch (err) {
      onNotify(err instanceof ApiError ? err.detail : 'Failed to generate recovery proposal');
    }
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-semibold text-zinc-100">Root Cause Analysis</h1>
          <p className="text-xs text-zinc-400">
            Evidence-grounded confirmed and predictive diagnoses (cutoff enforced).
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <select
            aria-label="Filter by analysis type"
            value={analysisType}
            onChange={(e) => setAnalysisType(e.target.value)}
            className="rounded border border-zinc-700 bg-zinc-900 px-2.5 py-1.5 text-xs text-zinc-200"
          >
            <option value="">All Types</option>
            <option value="confirmed">confirmed</option>
            <option value="predictive">predictive</option>
          </select>
          <select
            aria-label="Filter by RCA status"
            value={rcaStatus}
            onChange={(e) => setRcaStatus(e.target.value)}
            className="rounded border border-zinc-700 bg-zinc-900 px-2.5 py-1.5 text-xs text-zinc-200"
          >
            <option value="">All Statuses</option>
            <option value="completed">completed</option>
            <option value="provisional">provisional</option>
            <option value="superseded">superseded</option>
            <option value="failed">failed</option>
          </select>
          <select
            aria-label="Filter by severity"
            value={severity}
            onChange={(e) => setSeverity(e.target.value)}
            className="rounded border border-zinc-700 bg-zinc-900 px-2.5 py-1.5 text-xs text-zinc-200"
          >
            <option value="">All Severities</option>
            <option value="critical">critical</option>
            <option value="high">high</option>
            <option value="medium">medium</option>
            <option value="low">low</option>
          </select>
        </div>
      </div>

      {loading ? (
        <LoadingSkeleton rows={5} />
      ) : error ? (
        <ErrorBanner message={error} />
      ) : items.length === 0 ? (
        <EmptyState
          title="No RCA reports found"
          description="Trigger RCA from a failed execution or wait for the RCA stream worker."
        />
      ) : (
        <div className="overflow-x-auto rounded-md border border-zinc-800">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-zinc-800 bg-zinc-900/80 text-zinc-400">
              <tr>
                <th className="px-3 py-2.5">RCA ID</th>
                <th className="px-3 py-2.5">Type</th>
                <th className="px-3 py-2.5">Failure Type</th>
                <th className="px-3 py-2.5">Severity</th>
                <th className="px-3 py-2.5">Status</th>
                <th className="px-3 py-2.5">Method</th>
                <th className="px-3 py-2.5">Evidence</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-800/70">
              {items.map((r) => (
                <tr
                  key={r.report_id}
                  onClick={() => setSelected(r)}
                  className={`cursor-pointer hover:bg-zinc-900/60 ${
                    selected?.report_id === r.report_id ? 'bg-sky-500/10' : ''
                  }`}
                >
                  <td className="px-3 py-2 font-mono text-zinc-200">
                    {r.report_id.slice(0, 8)}...
                  </td>
                  <td className="px-3 py-2">
                    <StatusBadge
                      value={r.analysis_type}
                      tone={r.analysis_type === 'confirmed' ? 'blue' : 'amber'}
                    />
                  </td>
                  <td className="px-3 py-2 font-mono text-zinc-300">{r.failure_type}</td>
                  <td className="px-3 py-2 font-mono text-zinc-300">{r.severity}</td>
                  <td className="px-3 py-2">
                    <StatusBadge value={r.rca_status} />
                  </td>
                  <td className="px-3 py-2 font-mono text-zinc-400">{r.analysis_method}</td>
                  <td className="px-3 py-2 font-mono text-zinc-300">{r.evidence.length}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {selected ? (
        <section className="rounded-md border border-zinc-800 bg-zinc-900/50 p-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold text-zinc-100">
                RCA Diagnosis ({selected.analysis_type})
              </h2>
              <p className="font-mono text-xs text-zinc-400">
                Execution: {selected.execution_id} · Cutoff:{' '}
                {selected.evidence_cutoff_at ?? 'terminal'}
              </p>
            </div>
            {permissions.includes('recovery.proposals.create') ? (
              <button
                type="button"
                onClick={() => void handleGenerateProposal(selected.report_id)}
                className="rounded border border-sky-500/40 bg-sky-500/15 px-3 py-1.5 text-xs font-medium text-sky-300 hover:bg-sky-500/25"
              >
                Generate Recovery Proposal
              </button>
            ) : null}
          </div>
          <p className="text-xs leading-relaxed text-zinc-200">{selected.root_cause}</p>
          <div className="rounded border border-zinc-800 bg-zinc-950/60 p-3">
            <p className="text-xs font-medium text-zinc-300">
              Supporting Evidence ({selected.evidence.length})
            </p>
            <ul className="mt-2 space-y-1 text-xs text-zinc-400 font-mono">
              {selected.evidence.map((ev, idx) => (
                <li key={idx}>
                  {String(ev.evidence_id ?? `ev-${idx}`)}: {String(ev.summary ?? ev.event_type ?? JSON.stringify(ev))}
                </li>
              ))}
            </ul>
          </div>
        </section>
      ) : null}
    </div>
  );
}

