import { useEffect, useState } from 'react';
import { dashboardApi } from '../api/dashboard';
import { ApiError } from '../api/client';
import { EmptyState, ErrorBanner, LoadingSkeleton } from '../components/ui/DataState';
import { StatusBadge } from '../components/ui/StatusBadge';
import type { ShadowPredictionResponse } from '../types/api';

export interface PredictionsPageProps {
  refreshTick: number;
}

export function PredictionsPage({ refreshTick }: PredictionsPageProps): JSX.Element {
  const [items, setItems] = useState<ShadowPredictionResponse[]>([]);
  const [alertsOnly, setAlertsOnly] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    dashboardApi
      .listShadowPredictions(
        { limit: 50, is_alert: alertsOnly ? true : undefined },
        controller.signal,
      )
      .then((res) => setItems(res.items))
      .catch((err: unknown) => {
        if (err instanceof DOMException && err.name === 'AbortError') return;
        setError(err instanceof ApiError ? err.detail : 'Failed to load shadow predictions');
      })
      .finally(() => setLoading(false));

    return () => controller.abort();
  }, [refreshTick, alertsOnly]);

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-semibold text-zinc-100">Shadow Failure Predictions</h1>
          <p className="text-xs text-zinc-400">
            Read-only in-flight risk scores (23-feature XGBoost, calibrated threshold 0.58).
            Predictions represent elevated risk, not confirmed failures.
          </p>
        </div>
        <label className="flex items-center gap-2 text-xs text-zinc-300">
          <input
            type="checkbox"
            checked={alertsOnly}
            onChange={(e) => setAlertsOnly(e.target.checked)}
            className="rounded border-zinc-700 bg-zinc-900"
          />
          Alerts only (p &ge; 0.58)
        </label>
      </div>

      {loading ? (
        <LoadingSkeleton rows={5} />
      ) : error ? (
        <ErrorBanner message={error} />
      ) : items.length === 0 ? (
        <EmptyState
          title="No shadow predictions recorded"
          description="Predictions appear when checkpoint events are evaluated by the shadow worker."
        />
      ) : (
        <div className="overflow-x-auto rounded-md border border-zinc-800">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-zinc-800 bg-zinc-900/80 text-zinc-400">
              <tr>
                <th className="px-3 py-2.5">Prediction ID</th>
                <th className="px-3 py-2.5">Execution ID</th>
                <th className="px-3 py-2.5">Checkpoint</th>
                <th className="px-3 py-2.5">Risk Probability</th>
                <th className="px-3 py-2.5">Alert</th>
                <th className="px-3 py-2.5">Model / Schema</th>
                <th className="px-3 py-2.5">Exec Status</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-800/70">
              {items.map((p) => {
                const pct = Math.round(p.risk_probability * 100);
                return (
                  <tr key={p.prediction_id} className="hover:bg-zinc-900/60">
                    <td className="px-3 py-2 font-mono text-zinc-300">
                      {p.prediction_id.slice(0, 8)}...
                    </td>
                    <td className="px-3 py-2 font-mono text-zinc-300">
                      {p.execution_id.slice(0, 8)}...
                    </td>
                    <td className="px-3 py-2 font-mono text-zinc-300">{p.checkpoint_policy}</td>
                    <td className="px-3 py-2">
                      <div className="flex items-center gap-2">
                        <div className="h-1.5 w-20 overflow-hidden rounded bg-zinc-800">
                          <div
                            className={`h-full ${p.is_alert ? 'bg-amber-400' : 'bg-sky-500'}`}
                            style={{ width: `${pct}%` }}
                          />
                        </div>
                        <span className="font-mono text-zinc-200">
                          {p.risk_probability.toFixed(3)} / {p.threshold.toFixed(2)}
                        </span>
                      </div>
                    </td>
                    <td className="px-3 py-2">
                      <StatusBadge
                        value={p.is_alert ? 'predicted_risk' : 'below_threshold'}
                        tone={p.is_alert ? 'amber' : 'grey'}
                      />
                    </td>
                    <td className="px-3 py-2 font-mono text-zinc-400">
                      {p.model_version} (v{p.feature_schema_version})
                    </td>
                    <td className="px-3 py-2">
                      <StatusBadge value={p.execution_status ?? 'unknown'} />
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

