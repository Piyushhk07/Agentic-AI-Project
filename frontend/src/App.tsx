import { useCallback, useEffect, useState } from 'react';
import { dashboardApi } from './api/dashboard';
import { Layout, type NavSection } from './components/layout/Layout';
import { AuditLogsPage } from './pages/AuditLogsPage';
import { DemoPage, SettingsPage } from './pages/DemoAndSettingsPages';
import { ExecutionHistoryPage } from './pages/ExecutionHistoryPage';
import { ExecutionsPage } from './pages/ExecutionsPage';
import { MutationLedgerPage } from './pages/MutationLedgerPage';
import { OverviewPage } from './pages/OverviewPage';
import { PredictionsPage } from './pages/PredictionsPage';
import { RcaPage } from './pages/RcaPage';
import { RecoveryCenterPage } from './pages/RecoveryCenterPage';
import { SystemHealthPage } from './pages/SystemHealthPage';

export function App(): JSX.Element {
  const [section, setSection] = useState<NavSection>('overview');
  const [darkMode, setDarkMode] = useState(true);
  const [reviewerId, setReviewerId] = useState('alice.sre');
  const [pollSeconds, setPollSeconds] = useState(0);
  const [refreshTick, setRefreshTick] = useState(0);
  const [apiOnline, setApiOnline] = useState<boolean | null>(null);
  const [toast, setToast] = useState<string | null>(null);

  const notify = useCallback((msg: string) => {
    setToast(msg);
  }, []);

  useEffect(() => {
    if (!toast) return;
    const timer = window.setTimeout(() => setToast(null), 5000);
    return () => window.clearTimeout(timer);
  }, [toast]);

  useEffect(() => {
    const controller = new AbortController();
    dashboardApi
      .getInfrastructureHealth(controller.signal)
      .then(() => setApiOnline(true))
      .catch((err: unknown) => {
        if (err instanceof DOMException && err.name === 'AbortError') return;
        setApiOnline(false);
      });
    return () => controller.abort();
  }, [refreshTick]);

  useEffect(() => {
    if (pollSeconds <= 0) return;
    const id = window.setInterval(() => setRefreshTick((t) => t + 1), pollSeconds * 1000);
    return () => window.clearInterval(id);
  }, [pollSeconds]);

  const triggerRefresh = (): void => setRefreshTick((t) => t + 1);

  return (
    <Layout
      activeSection={section}
      onSelectSection={setSection}
      apiOnline={apiOnline}
      reviewerId={reviewerId}
      darkMode={darkMode}
      onToggleTheme={() => setDarkMode((d) => !d)}
      onRefresh={triggerRefresh}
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
        <ExecutionsPage refreshTick={refreshTick} reviewerId={reviewerId} onNotify={notify} />
      )}
      {section === 'predictions' && <PredictionsPage refreshTick={refreshTick} />}
      {section === 'rca' && (
        <RcaPage
          refreshTick={refreshTick}
          reviewerId={reviewerId}
          onNotify={notify}
          onProposalCreated={() => setSection('recovery')}
        />
      )}
      {section === 'recovery' && (
        <RecoveryCenterPage
          refreshTick={refreshTick}
          reviewerId={reviewerId}
          onNotify={notify}
          onExecuted={() => setSection('history')}
        />
      )}
      {section === 'history' && (
        <ExecutionHistoryPage refreshTick={refreshTick} reviewerId={reviewerId} onNotify={notify} />
      )}
      {section === 'mutations' && <MutationLedgerPage refreshTick={refreshTick} />}
      {section === 'audit' && <AuditLogsPage refreshTick={refreshTick} />}
      {section === 'health' && <SystemHealthPage refreshTick={refreshTick} />}
      {section === 'demo' && (
        <DemoPage
          reviewerId={reviewerId}
          onNotify={notify}
          onNavigateRecovery={() => setSection('recovery')}
        />
      )}
      {section === 'settings' && (
        <SettingsPage
          reviewerId={reviewerId}
          onChangeReviewerId={setReviewerId}
          pollSeconds={pollSeconds}
          onChangePollSeconds={setPollSeconds}
        />
      )}
    </Layout>
  );
}

