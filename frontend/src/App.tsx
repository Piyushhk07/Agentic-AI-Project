import { useCallback, useEffect, useState } from 'react';
import { setSessionExpiredHandler } from './api/client';
import { dashboardApi } from './api/dashboard';
import { Layout, type NavSection } from './components/layout/Layout';
import { AuditLogsPage } from './pages/AuditLogsPage';
import { DemoPage, SettingsPage } from './pages/DemoAndSettingsPages';
import { ExecutionHistoryPage } from './pages/ExecutionHistoryPage';
import { ExecutionsPage } from './pages/ExecutionsPage';
import { LoginPage } from './pages/LoginPage';
import { MutationLedgerPage } from './pages/MutationLedgerPage';
import { OverviewPage } from './pages/OverviewPage';
import { PredictionsPage } from './pages/PredictionsPage';
import { RcaPage } from './pages/RcaPage';
import { RecoveryCenterPage } from './pages/RecoveryCenterPage';
import { SystemHealthPage } from './pages/SystemHealthPage';
import { UsersPage } from './pages/UsersPage';
import type { AuthUser } from './types/api';

export function App(): JSX.Element {
  const [user, setUser] = useState<AuthUser | null>(null);
  const [authChecking, setAuthChecking] = useState(true);
  const [sessionNotice, setSessionNotice] = useState<string | null>(null);

  const [section, setSection] = useState<NavSection>('overview');
  const [darkMode, setDarkMode] = useState(true);
  const [pollSeconds, setPollSeconds] = useState(0);
  const [refreshTick, setRefreshTick] = useState(0);
  const [apiOnline, setApiOnline] = useState<boolean | null>(null);
  const [toast, setToast] = useState<string | null>(null);

  const notify = useCallback((msg: string) => {
    setToast(msg);
  }, []);

  useEffect(() => {
    setSessionExpiredHandler(() => {
      setUser(null);
      setSessionNotice('Your session has expired. Please sign in again.');
    });
    return () => setSessionExpiredHandler(null);
  }, []);

  useEffect(() => {
    dashboardApi
      .refreshSession()
      .then((res) => {
        setUser(res.user);
        setSessionNotice(null);
      })
      .catch(() => {
        setUser(null);
      })
      .finally(() => setAuthChecking(false));
  }, []);

  useEffect(() => {
    if (!toast) return;
    const timer = window.setTimeout(() => setToast(null), 5000);
    return () => window.clearTimeout(timer);
  }, [toast]);

  useEffect(() => {
    if (!user) return;
    const controller = new AbortController();
    dashboardApi
      .getInfrastructureHealth(controller.signal)
      .then(() => setApiOnline(true))
      .catch((err: unknown) => {
        if (err instanceof DOMException && err.name === 'AbortError') return;
        setApiOnline(false);
      });
    return () => controller.abort();
  }, [user, refreshTick]);

  useEffect(() => {
    if (!user || pollSeconds <= 0) return;
    const id = window.setInterval(() => setRefreshTick((t) => t + 1), pollSeconds * 1000);
    return () => window.clearInterval(id);
  }, [user, pollSeconds]);

  const handleLogout = async (): Promise<void> => {
    await dashboardApi.logout();
    setUser(null);
    setSection('overview');
  };

  if (authChecking) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-zinc-950 text-xs text-zinc-400">
        Verifying session...
      </div>
    );
  }

  if (!user) {
    return (
      <LoginPage
        sessionNotice={sessionNotice}
        onLoginSuccess={(u) => {
          setUser(u);
          setSessionNotice(null);
          setSection('overview');
        }}
      />
    );
  }

  const triggerRefresh = (): void => setRefreshTick((t) => t + 1);

  return (
    <Layout
      activeSection={section}
      onSelectSection={setSection}
      apiOnline={apiOnline}
      user={user}
      darkMode={darkMode}
      onToggleTheme={() => setDarkMode((d) => !d)}
      onRefresh={triggerRefresh}
      onLogout={() => void handleLogout()}
    >
      {toast ? (
        <div
          role="status"
          className="mb-4 rounded border border-sky-500/30 bg-sky-500/10 px-3 py-2 text-xs text-sky-300"
        >
          {toast}
        </div>
      ) : null}

      {section === 'overview' && <OverviewPage refreshTick={refreshTick} />}
      {section === 'executions' && (
        <ExecutionsPage
          refreshTick={refreshTick}
          permissions={user.permissions}
          onNotify={notify}
        />
      )}
      {section === 'predictions' && <PredictionsPage refreshTick={refreshTick} />}
      {section === 'rca' && (
        <RcaPage
          refreshTick={refreshTick}
          permissions={user.permissions}
          onNotify={notify}
          onProposalCreated={() => setSection('recovery')}
        />
      )}
      {section === 'recovery' && (
        <RecoveryCenterPage
          refreshTick={refreshTick}
          permissions={user.permissions}
          onNotify={notify}
          onExecuted={() => setSection('history')}
        />
      )}
      {section === 'history' && (
        <ExecutionHistoryPage
          refreshTick={refreshTick}
          permissions={user.permissions}
          onNotify={notify}
        />
      )}
      {section === 'mutations' && <MutationLedgerPage refreshTick={refreshTick} />}
      {section === 'audit' && <AuditLogsPage refreshTick={refreshTick} />}
      {section === 'health' && <SystemHealthPage refreshTick={refreshTick} />}
      {section === 'demo' && (
        <DemoPage onNotify={notify} onNavigateRecovery={() => setSection('recovery')} />
      )}
      {section === 'users' && (
        <UsersPage
          refreshTick={refreshTick}
          currentUserId={user.user_id}
          onNotify={notify}
        />
      )}
      {section === 'settings' && (
        <SettingsPage
          user={user}
          pollSeconds={pollSeconds}
          onChangePollSeconds={setPollSeconds}
        />
      )}
    </Layout>
  );
}
