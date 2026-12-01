import { useEffect, useState } from 'react';
import { dashboardApi } from '../api/dashboard';
import { ApiError } from '../api/client';
import { EmptyState, ErrorBanner, LoadingSkeleton } from '../components/ui/DataState';
import type { AuditEventResponse } from '../types/api';

export interface AuditLogsPageProps {
  refreshTick: number;
}

export function AuditLogsPage({ refreshTick }: AuditLogsPageProps): JSX.Element {
  const [items, setItems] = useState<AuditEventResponse[]>([]);
  const [actorFilter, setActorFilter] = useState('');
  const [actionFilter, setActionFilter] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    dashboardApi
      .listAuditLogs(
        {
          limit: 50,
          actor: actorFilter || undefined,
          action: actionFilter || undefined,
        },
        controller.signal,
      )
      .then((res) => setItems(res.items))
      .catch((err: unknown) => {
        if (err instanceof DOMException && err.name === 'AbortError') return;
        setError(err instanceof ApiError ? err.detail : 'Failed to load audit logs');
      })
      .finally(() => setLoading(false));

    return () => controller.abort();
  }, [refreshTick, actorFilter, actionFilter]);

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-semibold text-zinc-100">Audit Logs</h1>
          <p className="text-xs text-zinc-400">
            Immutable, read-only audit trail across proposals, approvals, executions, and rollbacks.
          </p>
        </div>
        <div className="flex gap-2">
          <input
            type="text"
            aria-label="Filter by actor"
            placeholder="Filter actor..."
            value={actorFilter}
            onChange={(e) => setActorFilter(e.target.value)}
            className="rounded border border-zinc-700 bg-zinc-900 px-2.5 py-1.5 text-xs text-zinc-200 placeholder-zinc-500"
          />
          <input
            type="text"
            aria-label="Filter by action"
            placeholder="Filter action..."
            value={actionFilter}
            onChange={(e) => setActionFilter(e.target.value)}
            className="rounded border border-zinc-700 bg-zinc-900 px-2.5 py-1.5 text-xs text-zinc-200 placeholder-zinc-500"
          />
        </div>
      </div>

      {loading ? (
        <LoadingSkeleton rows={5} />
      ) : error ? (
        <ErrorBanner message={error} />
      ) : items.length === 0 ? (
        <EmptyState
          title="No audit events recorded"
          description="Audit events are created automatically on every proposal, approval, and execution."
        />
      ) : (
        <div className="overflow-x-auto rounded-md border border-zinc-800">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-zinc-800 bg-zinc-900/80 text-zinc-400">
              <tr>
                <th className="px-3 py-2.5">Actor</th>
                <th className="px-3 py-2.5">Action</th>
                <th className="px-3 py-2.5">Resource</th>
                <th className="px-3 py-2.5">Transition</th>
                <th className="px-3 py-2.5">Reason</th>
                <th className="px-3 py-2.5">Timestamp</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-800/70">
              {items.map((ev, idx) => (
                <tr key={ev.audit_id ?? idx} className="hover:bg-zinc-900/60">
                  <td className="px-3 py-2 font-mono text-zinc-200">{ev.actor}</td>
                  <td className="px-3 py-2 font-mono text-sky-400">{ev.action}</td>
                  <td className="px-3 py-2 font-mono text-zinc-400">
                    {ev.entity_type}:{ev.entity_id.slice(0, 8)}
                  </td>
                  <td className="px-3 py-2 font-mono text-zinc-300">
                    {ev.previous_status ?? '—'} &rarr; {ev.new_status ?? '—'}
                  </td>
                  <td className="px-3 py-2 text-zinc-400">{ev.reason ?? '—'}</td>
                  <td className="px-3 py-2 text-zinc-500">
                    {new Date(ev.created_at).toLocaleString()}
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

