import { useEffect, useState } from 'react';
import { dashboardApi } from '../api/dashboard';
import { ApiError } from '../api/client';
import { EmptyState, ErrorBanner, LoadingSkeleton } from '../components/ui/DataState';
import { StatusBadge } from '../components/ui/StatusBadge';
import type {
  ExecutionDetailResponse,
  ExecutionResponse,
  TelemetryEventResponse,
} from '../types/api';

export interface ExecutionsPageProps {
  refreshTick: number;
  permissions: string[];
  onNotify: (msg: string) => void;
}

export function ExecutionsPage({
  refreshTick,
  permissions,
  onNotify,
}: ExecutionsPageProps): JSX.Element {
  const [items, setItems] = useState<ExecutionResponse[]>([]);
  const [statusFilter, setStatusFilter] = useState('');
  const [categoryFilter, setCategoryFilter] = useState('');
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<ExecutionDetailResponse | null>(null);
  const [telemetry, setTelemetry] = useState<TelemetryEventResponse[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    dashboardApi
      .listExecutions(
        {
          limit: 50,
          status: statusFilter || undefined,
          failure_category: categoryFilter || undefined,
        },
        controller.signal,
      )
      .then(setItems)
      .catch((err: unknown) => {
        if (err instanceof DOMException && err.name === 'AbortError') return;
        setError(err instanceof ApiError ? err.detail : 'Failed to load executions');
      })
      .finally(() => setLoading(false));

    return () => controller.abort();
  }, [refreshTick, statusFilter, categoryFilter]);

  useEffect(() => {
    if (!selectedId) {
      setDetail(null);
      setTelemetry([]);
      return;
    }
    const controller = new AbortController();
    Promise.all([
      dashboardApi.getExecutionDetail(selectedId, controller.signal),
      dashboardApi.getExecutionTelemetry(selectedId, controller.signal),
    ])
      .then(([d, t]) => {
        setDetail(d);
        setTelemetry(t);
      })
      .catch((err: unknown) => {
        if (err instanceof DOMException && err.name === 'AbortError') return;
        onNotify(err instanceof ApiError ? err.detail : 'Failed to load execution detail');
      });
    return () => controller.abort();
  }, [selectedId, onNotify]);

  const handleEnqueueRca = async (executionId: string): Promise<void> => {
    try {
      await dashboardApi.enqueueRcaForExecution(executionId);
      onNotify(`RCA analysis queued for execution ${executionId.slice(0, 8)}`);
    } catch (err) {
      onNotify(err instanceof ApiError ? err.detail : 'Failed to enqueue RCA');
    }
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-semibold text-zinc-100">Agent Executions</h1>
          <p className="text-xs text-zinc-400">
            Simulated agent runs with step timelines, tool calls, and telemetry.
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <select
            aria-label="Filter by status"
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
            className="rounded border border-zinc-700 bg-zinc-900 px-2.5 py-1.5 text-xs text-zinc-200"
          >
            <option value="">All Statuses</option>
            <option value="succeeded">succeeded</option>
            <option value="failed">failed</option>
            <option value="timeout">timeout</option>
            <option value="running">running</option>
          </select>
          <input
            type="text"
            aria-label="Filter by failure category"
            placeholder="Failure category..."
            value={categoryFilter}
            onChange={(e) => setCategoryFilter(e.target.value)}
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
          title="No agent executions found"
          description="Use the E2E Demo tab to run a simulated execution."
        />
      ) : (
        <div className="overflow-x-auto rounded-md border border-zinc-800">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-zinc-800 bg-zinc-900/80 text-zinc-400">
              <tr>
                <th className="px-3 py-2.5">Execution ID</th>
                <th className="px-3 py-2.5">Status</th>
                <th className="px-3 py-2.5">Steps</th>
                <th className="px-3 py-2.5">Duration</th>
                <th className="px-3 py-2.5">Failure Category</th>
                <th className="px-3 py-2.5">Started</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-800/70">
              {items.map((ex) => (
                <tr
                  key={ex.execution_id}
                  onClick={() => setSelectedId(ex.execution_id)}
                  className={`cursor-pointer hover:bg-zinc-900/70 ${
                    selectedId === ex.execution_id ? 'bg-sky-500/10' : ''
                  }`}
                >
                  <td className="px-3 py-2 font-mono text-zinc-200">
                    {ex.execution_id.slice(0, 8)}...
                  </td>
                  <td className="px-3 py-2">
                    <StatusBadge value={ex.status} />
                  </td>
                  <td className="px-3 py-2 font-mono text-zinc-300">
                    {ex.total_steps} ({ex.failed_steps} failed)
                  </td>
                  <td className="px-3 py-2 font-mono text-zinc-300">
                    {ex.duration_ms !== null ? `${ex.duration_ms}ms` : '—'}
                  </td>
                  <td className="px-3 py-2 font-mono text-zinc-400">
                    {ex.failure_category ?? '—'}
                  </td>
                  <td className="px-3 py-2 text-zinc-400">
                    {new Date(ex.started_at).toLocaleString()}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {detail ? (
        <section className="rounded-md border border-zinc-800 bg-zinc-900/50 p-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold text-zinc-100">
                Execution Detail: <span className="font-mono">{detail.execution_id}</span>
              </h2>
              <p className="text-xs text-zinc-400">{detail.task_description}</p>
            </div>
            {permissions.includes('rca.trigger') ? (
              <button
                type="button"
                onClick={() => void handleEnqueueRca(detail.execution_id)}
                className="rounded border border-sky-500/40 bg-sky-500/15 px-3 py-1.5 text-xs font-medium text-sky-300 hover:bg-sky-500/25"
              >
                Trigger RCA Analysis
              </button>
            ) : null}
          </div>

          <div className="grid gap-3 md:grid-cols-2">
            <div className="rounded border border-zinc-800 bg-zinc-950/60 p-3">
              <p className="text-xs font-medium text-zinc-300">
                Steps ({detail.steps.length}) &amp; Tool Calls ({detail.tool_calls.length})
              </p>
              <ul className="mt-2 space-y-1.5 text-xs">
                {detail.steps.map((s) => (
                  <li key={s.step_id} className="flex items-center justify-between text-zinc-400">
                    <span className="font-mono">
                      #{s.step_number} {s.step_type}
                    </span>
                    <StatusBadge value={s.status} />
                  </li>
                ))}
              </ul>
            </div>
            <div className="rounded border border-zinc-800 bg-zinc-950/60 p-3">
              <p className="text-xs font-medium text-zinc-300">
                Telemetry Events ({telemetry.length})
              </p>
              <ul className="mt-2 max-h-40 space-y-1 overflow-y-auto text-xs">
                {telemetry.map((ev) => (
                  <li key={ev.event_id} className="flex items-center justify-between text-zinc-400">
                    <span className="font-mono">{ev.event_type}</span>
                    <StatusBadge value={ev.severity} />
                  </li>
                ))}
              </ul>
            </div>
          </div>
        </section>
      ) : null}
    </div>
  );
}

