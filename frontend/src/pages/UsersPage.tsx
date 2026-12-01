import { useEffect, useState, type FormEvent } from 'react';
import { UserPlus } from 'lucide-react';
import { dashboardApi } from '../api/dashboard';
import { ApiError } from '../api/client';
import { EmptyState, ErrorBanner, LoadingSkeleton } from '../components/ui/DataState';
import { StatusBadge } from '../components/ui/StatusBadge';
import type { AuthUser, UserRole } from '../types/api';

export interface UsersPageProps {
  refreshTick: number;
  currentUserId: string;
  onNotify: (msg: string) => void;
}

export function UsersPage({
  refreshTick,
  currentUserId,
  onNotify,
}: UsersPageProps): JSX.Element {
  const [users, setUsers] = useState<AuthUser[]>([]);
  const [search, setSearch] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [localTick, setLocalTick] = useState(0);

  const [newEmail, setNewEmail] = useState('');
  const [newName, setNewName] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [newRole, setNewRole] = useState<UserRole>('VIEWER');
  const [creating, setCreating] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    dashboardApi
      .listUsers({ limit: 50, search: search || undefined }, controller.signal)
      .then((res) => setUsers(res.items))
      .catch((err: unknown) => {
        if (err instanceof DOMException && err.name === 'AbortError') return;
        setError(err instanceof ApiError ? err.detail : 'Failed to load users');
      })
      .finally(() => setLoading(false));

    return () => controller.abort();
  }, [refreshTick, localTick, search]);

  const handleCreate = async (e: FormEvent): Promise<void> => {
    e.preventDefault();
    setCreating(true);
    try {
      const created = await dashboardApi.createUser({
        email: newEmail.trim(),
        display_name: newName.trim(),
        password: newPassword,
        role: newRole,
      });
      onNotify(`Created user ${created.email} (${created.role})`);
      setNewEmail('');
      setNewName('');
      setNewPassword('');
      setLocalTick((t) => t + 1);
    } catch (err) {
      onNotify(err instanceof ApiError ? err.detail : 'Failed to create user');
    } finally {
      setCreating(false);
    }
  };

  const handleRoleChange = async (userId: string, role: UserRole): Promise<void> => {
    try {
      await dashboardApi.updateUserRole(userId, role, 'Updated via Admin Console');
      onNotify(`Updated role to ${role}`);
      setLocalTick((t) => t + 1);
    } catch (err) {
      onNotify(err instanceof ApiError ? err.detail : 'Failed to update role');
    }
  };

  const handleToggleStatus = async (user: AuthUser): Promise<void> => {
    const next = user.account_status === 'active' ? 'disabled' : 'active';
    try {
      await dashboardApi.updateUserStatus(user.user_id, next, 'Updated via Admin Console');
      onNotify(`Account ${user.email} is now ${next}`);
      setLocalTick((t) => t + 1);
    } catch (err) {
      onNotify(err instanceof ApiError ? err.detail : 'Failed to update account status');
    }
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-semibold text-zinc-100">User Management (ADMIN)</h1>
          <p className="text-xs text-zinc-400">
            Provision accounts, assign RBAC roles, and disable or re-enable access.
          </p>
        </div>
        <input
          type="text"
          aria-label="Search users"
          placeholder="Search email or name..."
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          className="rounded border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs text-zinc-200 placeholder-zinc-500"
        />
      </div>

      <form
        onSubmit={(e) => void handleCreate(e)}
        className="grid gap-2 rounded-md border border-zinc-800 bg-zinc-900/50 p-4 text-xs md:grid-cols-5"
      >
        <input
          type="email"
          required
          aria-label="New user email"
          placeholder="Email..."
          value={newEmail}
          onChange={(e) => setNewEmail(e.target.value)}
          className="rounded border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 text-zinc-200"
        />
        <input
          type="text"
          required
          aria-label="New user display name"
          placeholder="Display name..."
          value={newName}
          onChange={(e) => setNewName(e.target.value)}
          className="rounded border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 text-zinc-200"
        />
        <input
          type="password"
          required
          minLength={10}
          aria-label="New user password"
          placeholder="Password (min 10 chars)..."
          value={newPassword}
          onChange={(e) => setNewPassword(e.target.value)}
          className="rounded border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 text-zinc-200"
        />
        <select
          aria-label="New user role"
          value={newRole}
          onChange={(e) => setNewRole(e.target.value as UserRole)}
          className="rounded border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 text-zinc-200"
        >
          <option value="VIEWER">VIEWER</option>
          <option value="OPERATOR">OPERATOR</option>
          <option value="REVIEWER">REVIEWER</option>
          <option value="ADMIN">ADMIN</option>
        </select>
        <button
          type="submit"
          disabled={creating}
          className="inline-flex items-center justify-center gap-1.5 rounded bg-sky-600 px-3 py-1.5 font-medium text-white hover:bg-sky-500 disabled:opacity-50"
        >
          <UserPlus className="h-3.5 w-3.5" />
          {creating ? 'Creating...' : 'Create User'}
        </button>
      </form>

      {loading ? (
        <LoadingSkeleton rows={4} />
      ) : error ? (
        <ErrorBanner message={error} />
      ) : users.length === 0 ? (
        <EmptyState title="No users found" description="Create a user above." />
      ) : (
        <div className="overflow-x-auto rounded-md border border-zinc-800">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-zinc-800 bg-zinc-900/80 text-zinc-400">
              <tr>
                <th className="px-3 py-2.5">Email</th>
                <th className="px-3 py-2.5">Name</th>
                <th className="px-3 py-2.5">Role</th>
                <th className="px-3 py-2.5">Status</th>
                <th className="px-3 py-2.5">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-800/70">
              {users.map((u) => {
                const isSelf = u.user_id === currentUserId;
                return (
                  <tr key={u.user_id} className="hover:bg-zinc-900/60">
                    <td className="px-3 py-2 font-mono text-zinc-200">{u.email}</td>
                    <td className="px-3 py-2 text-zinc-300">{u.display_name}</td>
                    <td className="px-3 py-2">
                      <select
                        aria-label={`Role for ${u.email}`}
                        disabled={isSelf}
                        value={u.role}
                        onChange={(e) => void handleRoleChange(u.user_id, e.target.value as UserRole)}
                        className="rounded border border-zinc-700 bg-zinc-950 px-2 py-1 font-mono text-xs text-zinc-200 disabled:opacity-50"
                      >
                        <option value="VIEWER">VIEWER</option>
                        <option value="OPERATOR">OPERATOR</option>
                        <option value="REVIEWER">REVIEWER</option>
                        <option value="ADMIN">ADMIN</option>
                      </select>
                    </td>
                    <td className="px-3 py-2">
                      <StatusBadge
                        value={u.account_status}
                        tone={u.account_status === 'active' ? 'green' : 'red'}
                      />
                    </td>
                    <td className="px-3 py-2">
                      <button
                        type="button"
                        disabled={isSelf}
                        onClick={() => void handleToggleStatus(u)}
                        className="rounded border border-zinc-700 bg-zinc-800 px-2.5 py-1 text-xs text-zinc-200 hover:bg-zinc-700 disabled:opacity-40"
                      >
                        {u.account_status === 'active' ? 'Disable' : 'Enable'}
                      </button>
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

