import type { ReactNode } from 'react';
import {
  Activity,
  AlertOctagon,
  BookOpen,
  Cpu,
  Database,
  FileSearch,
  HeartPulse,
  LayoutDashboard,
  LogOut,
  Moon,
  RefreshCw,
  Settings,
  ShieldAlert,
  Sun,
  Terminal,
  Users,
} from 'lucide-react';
import type { AuthUser } from '../../types/api';

export type NavSection =
  | 'overview'
  | 'executions'
  | 'predictions'
  | 'rca'
  | 'recovery'
  | 'history'
  | 'mutations'
  | 'audit'
  | 'health'
  | 'demo'
  | 'users'
  | 'settings';

export interface NavItem {
  id: NavSection;
  label: string;
  icon: ReactNode;
  requiredPermission?: string;
}

export const NAV_ITEMS: NavItem[] = [
  { id: 'overview', label: 'Overview', icon: <LayoutDashboard className="h-4 w-4" /> },
  { id: 'executions', label: 'Agent Executions', icon: <Cpu className="h-4 w-4" /> },
  { id: 'predictions', label: 'Predictions', icon: <Activity className="h-4 w-4" /> },
  { id: 'rca', label: 'Root Cause Analysis', icon: <FileSearch className="h-4 w-4" /> },
  { id: 'recovery', label: 'Recovery Center', icon: <ShieldAlert className="h-4 w-4" /> },
  { id: 'history', label: 'Execution History', icon: <Terminal className="h-4 w-4" /> },
  { id: 'mutations', label: 'Mutation Ledger', icon: <Database className="h-4 w-4" /> },
  {
    id: 'audit',
    label: 'Audit Logs',
    icon: <BookOpen className="h-4 w-4" />,
    requiredPermission: 'audit.read',
  },
  { id: 'health', label: 'System Health', icon: <HeartPulse className="h-4 w-4" /> },
  {
    id: 'demo',
    label: 'E2E Demo',
    icon: <AlertOctagon className="h-4 w-4" />,
    requiredPermission: 'executions.simulate',
  },
  {
    id: 'users',
    label: 'Users',
    icon: <Users className="h-4 w-4" />,
    requiredPermission: 'users.manage',
  },
  { id: 'settings', label: 'Settings', icon: <Settings className="h-4 w-4" /> },
];

export interface LayoutProps {
  activeSection: NavSection;
  onSelectSection: (section: NavSection) => void;
  apiOnline: boolean | null;
  user: AuthUser;
  darkMode: boolean;
  onToggleTheme: () => void;
  onRefresh: () => void;
  onLogout: () => void;
  children: ReactNode;
}

export function Layout({
  activeSection,
  onSelectSection,
  apiOnline,
  user,
  darkMode,
  onToggleTheme,
  onRefresh,
  onLogout,
  children,
}: LayoutProps): JSX.Element {
  const visibleItems = NAV_ITEMS.filter(
    (item) => !item.requiredPermission || user.permissions.includes(item.requiredPermission),
  );

  return (
    <div
      className={`min-h-screen flex flex-col md:flex-row ${
        darkMode ? 'bg-zinc-950 text-zinc-100' : 'bg-zinc-50 text-zinc-900'
      }`}
    >
      <aside
        className={`w-full md:w-60 shrink-0 border-b md:border-b-0 md:border-r ${
          darkMode ? 'border-zinc-800 bg-zinc-950' : 'border-zinc-200 bg-white'
        }`}
      >
        <div className="flex items-center justify-between border-b border-zinc-800/80 px-4 py-3.5">
          <div>
            <p className="text-xs font-semibold uppercase tracking-wider text-sky-400">
              Agentic Reliability
            </p>
            <p className="text-[11px] text-zinc-500">Recovery Ops Console</p>
          </div>
          <span className="rounded border border-amber-500/30 bg-amber-500/10 px-1.5 py-0.5 font-mono text-[10px] text-amber-400">
            SIMULATOR
          </span>
        </div>
        <nav aria-label="Main Navigation" className="flex flex-wrap gap-1 p-2 md:flex-col">
          {visibleItems.map((item) => {
            const active = activeSection === item.id;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => onSelectSection(item.id)}
                className={`flex items-center gap-2.5 rounded-md px-3 py-2 text-left text-xs font-medium transition-colors ${
                  active
                    ? 'bg-sky-500/15 text-sky-400 border border-sky-500/30'
                    : darkMode
                      ? 'text-zinc-400 hover:bg-zinc-900 hover:text-zinc-200'
                      : 'text-zinc-600 hover:bg-zinc-100 hover:text-zinc-900'
                }`}
              >
                {item.icon}
                <span>{item.label}</span>
              </button>
            );
          })}
        </nav>
      </aside>

      <div className="flex flex-1 flex-col min-w-0">
        <header
          className={`flex flex-wrap items-center justify-between gap-3 border-b px-5 py-3 ${
            darkMode ? 'border-zinc-800 bg-zinc-950/90' : 'border-zinc-200 bg-white'
          }`}
        >
          <div className="flex flex-wrap items-center gap-3">
            <span
              className={`inline-flex items-center gap-1.5 rounded border px-2 py-0.5 font-mono text-xs ${
                apiOnline === true
                  ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-400'
                  : apiOnline === false
                    ? 'border-rose-500/30 bg-rose-500/10 text-rose-400'
                    : 'border-zinc-700 bg-zinc-800 text-zinc-400'
              }`}
            >
              <span
                className={`h-1.5 w-1.5 rounded-full ${
                  apiOnline === true
                    ? 'bg-emerald-400'
                    : apiOnline === false
                      ? 'bg-rose-400'
                      : 'bg-zinc-500'
                }`}
              />
              {apiOnline === true ? 'API Connected' : apiOnline === false ? 'API Offline' : 'Checking API'}
            </span>
            <span className="font-mono text-xs text-zinc-400">
              {user.display_name} (<strong className="text-sky-400">{user.role}</strong>)
            </span>
          </div>

          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={onRefresh}
              className="inline-flex items-center gap-1.5 rounded border border-zinc-700 bg-zinc-900 px-2.5 py-1.5 text-xs font-medium text-zinc-200 hover:bg-zinc-800"
            >
              <RefreshCw className="h-3.5 w-3.5" />
              Refresh
            </button>
            <button
              type="button"
              onClick={onToggleTheme}
              aria-label="Toggle theme"
              className="rounded border border-zinc-700 bg-zinc-900 p-1.5 text-zinc-300 hover:bg-zinc-800"
            >
              {darkMode ? <Sun className="h-3.5 w-3.5" /> : <Moon className="h-3.5 w-3.5" />}
            </button>
            <button
              type="button"
              onClick={onLogout}
              className="inline-flex items-center gap-1.5 rounded border border-zinc-700 bg-zinc-900 px-2.5 py-1.5 text-xs font-medium text-zinc-200 hover:bg-zinc-800"
            >
              <LogOut className="h-3.5 w-3.5" />
              Logout
            </button>
          </div>
        </header>

        <main className="flex-1 p-5">{children}</main>
      </div>
    </div>
  );
}
