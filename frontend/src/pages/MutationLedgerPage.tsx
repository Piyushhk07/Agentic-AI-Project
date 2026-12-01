import { useEffect, useState } from 'react';
import { dashboardApi } from '../api/dashboard';
import { ApiError } from '../api/client';
import { EmptyState, ErrorBanner, LoadingSkeleton } from '../components/ui/DataState';
import { StatusBadge } from '../components/ui/StatusBadge';
import type { SimulatorMutationSummaryResponse } from '../types/api';

export interface MutationLedgerPageProps {
  refreshTick: number;
}

export function MutationLedgerPage({ refreshTick }: MutationLedgerPageProps): JSX.Element {
  const [items, setItems] = useState<SimulatorMutationSummaryResponse[]>([]);
  const [statusFilter, setStatusFilter] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    dashboardApi
      .listMutations(
        { limit: 50, mutation_status: statusFilter || undefined },
        controller.signal,
      )
      .then((res) => setItems(res.items))
      .catch((err: unknown) => {
        if (err instanceof DOMException && err.name === 'AbortError') return;
        setError(err instanceof ApiError ? err.detail : 'Failed to load mutation ledger');
      })
      .finally(() => setLoading(false));

    return () => controller.abort();
  }, [refreshTick, statusFilter]);

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-semibold text-zinc-100">Simulator Mutation Ledger</h1>
          <p className="text-xs text-zinc-400">
            Durable PostgreSQL ledger of atomic simulator state mutations (state snapshots omitted
            from summary table).
          </p>
        </div>
        <select
          aria-label="Filter by mutation status"
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value)}
          className="rounded border border-zinc-700 bg-zinc-900 px-2.5 py-1.5 text-xs text-zinc-200"
        >
          <option value="">All Statuses</option>
          <option value="committed">committed</option>
          <option value="reversed">reversed</option>
          <option value="failed">failed</option>
          <option value="unknown_outcome">unknown_outcome</option>
        </select>
      </div>

      {loading ? (
        <LoadingSkeleton rows={5} />
      ) : error ? (
        <ErrorBanner message={error} />
      ) : items.length === 0 ? (
        <EmptyState
          title="No simulator mutations recorded"
          description="Mutations appear when an approved recovery action executes in the simulator."
        />
      ) : (
        <div className="overflow-x-auto rounded-md border border-zinc-800">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-zinc-800 bg-zinc-900/80 text-zinc-400">
              <tr>
                <th className="px-3 py-2.5">Mutation ID</th>
                <th className="px-3 py-2.5">Action ID</th>
                <th className="px-3 py-2.5">Type</th>
                <th className="px-3 py-2.5">Target</th>
                <th className="px-3 py-2.5">Version</th>
                <th className="px-3 py-2.5">Status</th>
                <th className="px-3 py-2.5">Created</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-800/70">
              {items.map((m) => (
                <tr key={m.mutation_id} className="hover:bg-zinc-900/60">
                  <td className="px-3 py-2 font-mono text-zinc-200">
                    {m.mutation_id.slice(0, 8)}...
                  </td>
                  <td className="px-3 py-2 font-mono text-zinc-400">
                    {m.recovery_action_id.slice(0, 8)}...
                  </td>
                  <td className="px-3 py-2 font-mono text-zinc-300">{m.mutation_type}</td>
                  <td className="px-3 py-2 font-mono text-zinc-400">{m.target_resource}</td>
                  <td className="px-3 py-2 font-mono text-zinc-300">
                    v{m.pre_state_version} &rarr; v{m.post_state_version}
                  </td>
                  <td className="px-3 py-2">
                    <StatusBadge value={m.mutation_status} />
                  </td>
                  <td className="px-3 py-2 text-zinc-400">
                    {new Date(m.created_at).toLocaleString()}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

