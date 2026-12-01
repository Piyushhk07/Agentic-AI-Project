import { useState, type FormEvent } from 'react';
import { Lock } from 'lucide-react';
import { dashboardApi } from '../api/dashboard';
import { ApiError } from '../api/client';
import type { AuthUser } from '../types/api';

export interface LoginPageProps {
  onLoginSuccess: (user: AuthUser) => void;
  sessionNotice?: string | null;
}

export function LoginPage({ onLoginSuccess, sessionNotice }: LoginPageProps): JSX.Element {
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const handleSubmit = async (e: FormEvent): Promise<void> => {
    e.preventDefault();
    if (!email.trim() || !password) {
      setError('Email and password are required.');
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const res = await dashboardApi.login(email.trim(), password);
      onLoginSuccess(res.user);
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : 'Authentication failed');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="min-h-screen flex items-center justify-center bg-zinc-950 px-4 text-zinc-100">
      <div className="w-full max-w-sm rounded-lg border border-zinc-800 bg-zinc-900/80 p-6 shadow-xl">
        <div className="flex items-center gap-2.5">
          <div className="rounded-md border border-sky-500/30 bg-sky-500/10 p-2 text-sky-400">
            <Lock className="h-4 w-4" aria-hidden="true" />
          </div>
          <div>
            <h1 className="text-sm font-semibold text-zinc-100">Agentic Reliability Console</h1>
            <p className="text-xs text-zinc-400">Sign in with your platform account</p>
          </div>
        </div>

        {sessionNotice ? (
          <div
            role="status"
            className="mt-4 rounded border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-300"
          >
            {sessionNotice}
          </div>
        ) : null}

        {error ? (
          <div
            role="alert"
            className="mt-4 rounded border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-300"
          >
            {error}
          </div>
        ) : null}

        <form onSubmit={(e) => void handleSubmit(e)} className="mt-5 space-y-4 text-xs">
          <label className="block space-y-1">
            <span className="text-zinc-300">Email</span>
            <input
              type="email"
              required
              autoComplete="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="operator@agentic.local"
              className="w-full rounded border border-zinc-700 bg-zinc-950 px-3 py-2 text-zinc-100 placeholder-zinc-500"
            />
          </label>
          <label className="block space-y-1">
            <span className="text-zinc-300">Password</span>
            <input
              type="password"
              required
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="w-full rounded border border-zinc-700 bg-zinc-950 px-3 py-2 text-zinc-100"
            />
          </label>
          <button
            type="submit"
            disabled={busy}
            className="w-full rounded bg-sky-600 px-3 py-2 text-xs font-medium text-white hover:bg-sky-500 disabled:opacity-50"
          >
            {busy ? 'Signing in...' : 'Sign In'}
          </button>
        </form>
      </div>
    </div>
  );
}

