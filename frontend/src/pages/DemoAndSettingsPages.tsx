import { useState } from 'react';
import { Play } from 'lucide-react';
import { dashboardApi } from '../api/dashboard';
import { ApiError } from '../api/client';
import { StatusBadge } from '../components/ui/StatusBadge';

export interface DemoPageProps {
  reviewerId: string;
  onNotify: (msg: string) => void;
  onNavigateRecovery: () => void;
}

export function DemoPage({
  reviewerId,
  onNotify,
  onNavigateRecovery,
}: DemoPageProps): JSX.Element {
  const [scenario, setScenario] = useState<'rate_limit' | 'tool_timeout'>('rate_limit');
  const [busy, setBusy] = useState(false);
  const [stepsLog, setStepsLog] = useState<string[]>([]);

  const handleRunDemoPrep = async (): Promise<void> => {
    setBusy(true);
    setStepsLog([]);
    try {
      const sim = await dashboardApi.simulateExecution(
        scenario,
        Math.floor(Date.now() % 100000),
        reviewerId,
      );
      setStepsLog((prev) => [
        ...prev,
        `1. Simulated '${scenario}' execution ${sim.execution_id} (${sim.status}, ${sim.telemetry_events_persisted} telemetry events).`,
      ]);

      await dashboardApi.enqueueRcaForExecution(sim.execution_id, reviewerId);
      setStepsLog((prev) => [
        ...prev,
        `2. Enqueued confirmed RCA analysis for ${sim.execution_id}.`,
        '3. Next: open Root Cause Analysis or Recovery Center to review evidence, approve the proposal, dry-run, and execute in the simulator.',
      ]);
      onNotify('Demo simulation & RCA enqueued');
    } catch (err) {
      const msg = err instanceof ApiError ? err.detail : 'Demo step failed';
      setStepsLog((prev) => [...prev, `Error: ${msg}`]);
      onNotify(msg);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-lg font-semibold text-zinc-100">Guided End-to-End Demonstration</h1>
        <p className="text-xs text-zinc-400">
          Triggers real simulator execution, telemetry persistence, and RCA via backend APIs. Human
          approval and kill-switch gates are never bypassed.
        </p>
      </div>

      <div className="rounded-md border border-zinc-800 bg-zinc-900/50 p-4 space-y-3">
        <div className="flex flex-wrap items-center gap-3">
          <select
            aria-label="Demo failure scenario"
            value={scenario}
            onChange={(e) => setScenario(e.target.value as 'rate_limit' | 'tool_timeout')}
            className="rounded border border-zinc-700 bg-zinc-950 px-3 py-1.5 text-xs text-zinc-200"
          >
            <option value="rate_limit">rate_limit (reversible cooldown strategy)</option>
            <option value="tool_timeout">tool_timeout (bounded retry strategy)</option>
          </select>
          <button
            type="button"
            disabled={busy}
            onClick={() => void handleRunDemoPrep()}
            className="inline-flex items-center gap-1.5 rounded bg-sky-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-sky-500 disabled:opacity-50"
          >
            <Play className="h-3.5 w-3.5" />
            {busy ? 'Running Simulation...' : 'Start Guided Simulation'}
          </button>
          <button
            type="button"
            onClick={onNavigateRecovery}
            className="rounded border border-zinc-700 bg-zinc-800 px-3 py-1.5 text-xs font-medium text-zinc-200 hover:bg-zinc-700"
          >
            Go to Recovery Center
          </button>
          <StatusBadge value="human_approval_required" tone="amber" />
        </div>

        {stepsLog.length > 0 ? (
          <ul className="space-y-1.5 rounded border border-zinc-800 bg-zinc-950/70 p-3 font-mono text-xs text-zinc-300">
            {stepsLog.map((line, i) => (
              <li key={i}>{line}</li>
            ))}
          </ul>
        ) : null}
      </div>
    </div>
  );
}

export interface SettingsPageProps {
  reviewerId: string;
  onChangeReviewerId: (id: string) => void;
  pollSeconds: number;
  onChangePollSeconds: (sec: number) => void;
}

export function SettingsPage({
  reviewerId,
  onChangeReviewerId,
  pollSeconds,
  onChangePollSeconds,
}: SettingsPageProps): JSX.Element {
  return (
    <div className="space-y-4 max-w-lg">
      <div>
        <h1 className="text-lg font-semibold text-zinc-100">Operator Settings</h1>
        <p className="text-xs text-zinc-400">
          Configure reviewer identity header (X-Reviewer-Id) and controlled polling interval.
        </p>
      </div>
      <div className="rounded-md border border-zinc-800 bg-zinc-900/50 p-4 space-y-4 text-xs">
        <label className="block space-y-1">
          <span className="text-zinc-300">Reviewer Identity (X-Reviewer-Id)</span>
          <input
            type="text"
            value={reviewerId}
            onChange={(e) => onChangeReviewerId(e.target.value)}
            className="w-full rounded border border-zinc-700 bg-zinc-950 px-3 py-1.5 font-mono text-zinc-200"
          />
        </label>
        <label className="block space-y-1">
          <span className="text-zinc-300">Auto-Refresh Interval (seconds, 0 = manual)</span>
          <input
            type="number"
            min={0}
            max={300}
            value={pollSeconds}
            onChange={(e) => onChangePollSeconds(Number(e.target.value) || 0)}
            className="w-full rounded border border-zinc-700 bg-zinc-950 px-3 py-1.5 font-mono text-zinc-200"
          />
        </label>
      </div>
    </div>
  );
}

