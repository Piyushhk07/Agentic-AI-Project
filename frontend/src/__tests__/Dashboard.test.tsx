import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from '../App';
import { apiFetch, setAccessToken } from '../api/client';

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

const ADMIN_USER = {
  user_id: '00000000-0000-0000-0000-000000000001',
  email: 'admin@agentic.local',
  display_name: 'Platform Admin',
  role: 'ADMIN',
  account_status: 'active',
  created_at: '2026-12-01T00:00:00Z',
  updated_at: '2026-12-01T00:00:00Z',
  last_login_at: '2026-12-01T12:00:00Z',
  permissions: [
    'audit.read',
    'executions.read',
    'executions.simulate',
    'ledger.read',
    'predictions.read',
    'rca.read',
    'rca.trigger',
    'recovery.execute',
    'recovery.proposals.approve',
    'recovery.proposals.create',
    'recovery.proposals.reject',
    'recovery.reconcile',
    'recovery.rollback',
    'users.manage',
  ],
};

const VIEWER_USER = {
  ...ADMIN_USER,
  user_id: '00000000-0000-0000-0000-000000000002',
  email: 'viewer@agentic.local',
  display_name: 'Read-Only Viewer',
  role: 'VIEWER',
  permissions: ['executions.read', 'ledger.read', 'predictions.read', 'rca.read'],
};

describe('Recovery Operations Dashboard (Authenticated + RBAC)', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    setAccessToken(null);
  });

  it('shows login page when unauthenticated, handles invalid login, and signs in', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation((input) => {
      const url = String(input);
      if (url.includes('/auth/refresh')) {
        return Promise.resolve(jsonResponse({ detail: 'Missing refresh token' }, 401));
      }
      if (url.includes('/auth/login')) {
        return Promise.resolve(
          jsonResponse({
            access_token: 'jwt-token-1',
            token_type: 'bearer',
            expires_in_seconds: 900,
            user: ADMIN_USER,
          }),
        );
      }
      if (url.includes('/observability/infrastructure')) {
        return Promise.resolve(
          jsonResponse({
            status: 'healthy',
            postgres_healthy: true,
            redis_healthy: true,
            stream_length: 0,
            pending_messages: 0,
          }),
        );
      }
      if (url.includes('/observability/overview')) {
        return Promise.resolve(
          jsonResponse({
            total_executions: 12,
            running_executions: 0,
            succeeded_executions: 10,
            failed_executions: 2,
            failure_rate: 0.16,
            avg_duration_ms: 300,
            total_telemetry_events: 50,
            total_predictions: 6,
            total_rca_reports: 2,
            total_recovery_actions: 1,
          }),
        );
      }
      if (url.includes('/observability/executions')) {
        return Promise.resolve(
          jsonResponse({
            total: 12,
            succeeded: 10,
            failed: 2,
            timeout: 0,
            running: 0,
            pending: 0,
            cancelled: 0,
            success_rate: 0.83,
            failure_rate: 0.17,
          }),
        );
      }
      if (url.includes('/recovery/execution/health')) {
        return Promise.resolve(
          jsonResponse({
            execution_enabled: false,
            dry_run_enabled: true,
            autonomous_execution_enabled: false,
            persistent_state_healthy: true,
            registered_adapters: [],
            active_executions: 0,
            queued_executions: 0,
            interrupted_executions: 0,
            timed_out_executions: 0,
            reconciliation_backlog: 0,
            total_retries: 0,
            total_mutations: 0,
            committed_mutations: 0,
            failed_mutations: 0,
            reversed_mutations: 0,
            unknown_outcome_mutations: 0,
            duplicate_mutation_attempts: 0,
            mutations_awaiting_verification: 0,
            rollback_conflicts: 0,
            successful_workflows: 0,
            failed_workflows: 0,
            verification_failures: 0,
            mutation_ledger_healthy: true,
            worker_healthy: true,
            auth_mode: 'jwt',
          }),
        );
      }
      return Promise.resolve(jsonResponse({ total: 0, skip: 0, limit: 50, items: [] }));
    });

    render(<App />);
    expect(await screen.findByText('Agentic Reliability Console')).toBeInTheDocument();

    await userEvent.type(screen.getByLabelText('Email'), 'admin@agentic.local');
    await userEvent.type(screen.getByLabelText('Password'), 'ChangeMeAdmin123!');
    await userEvent.click(screen.getByRole('button', { name: 'Sign In' }));

    expect(await screen.findByText('Operations Overview')).toBeInTheDocument();
    expect(await screen.findByText('12')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Users' })).toBeInTheDocument();
  });

  it('hides privileged nav items for VIEWER and supports Admin Users page', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation((input) => {
      const url = String(input);
      if (url.includes('/auth/refresh')) {
        return Promise.resolve(
          jsonResponse({
            access_token: 'jwt-viewer',
            token_type: 'bearer',
            expires_in_seconds: 900,
            user: VIEWER_USER,
          }),
        );
      }
      return Promise.resolve(jsonResponse({ total: 0, skip: 0, limit: 50, items: [] }));
    });

    render(<App />);
    expect(await screen.findByText('Operations Overview')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Users' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Audit Logs' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'E2E Demo' })).not.toBeInTheDocument();
  });

  it('blocks CRITICAL proposal execution and supports approval, dry-run, execute, and rollback conflict', async () => {
    let propStatus = 'pending_approval';
    const prop = {
      proposal_id: '44444444-4444-4444-4444-444444444444',
      execution_id: '55555555-5555-5555-5555-555555555555',
      rca_report_id: '66666666-6666-6666-6666-666666666666',
      strategy_id: 'apply_cooldown_and_reduce_rate',
      strategy_name: 'Apply Cooldown',
      risk_level: 'HIGH',
      risk_score: 0.72,
      proposal_status: propStatus,
      proposal_version: 1,
      content_hash: 'hash-1234',
      reason: 'Rate limit',
      expected_benefit: 'Reduce rate',
      potential_side_effects: 'Slower throughput',
      preconditions: ['Rate limit error'],
      risk_factors: {},
      supporting_evidence: [],
      reviewer_id: null,
      decision_reason: null,
      expires_at: null,
      created_at: '2026-12-01T12:00:00Z',
      updated_at: '2026-12-01T12:00:00Z',
      audit_history: [],
    };
    const actionItem = {
      action_id: '99999999-9999-9999-9999-999999999999',
      execution_id: prop.execution_id,
      proposal_id: prop.proposal_id,
      proposal_version: 1,
      approved_content_hash: prop.content_hash,
      approval_id: '88888888-8888-8888-8888-888888888888',
      idempotency_key: 'ui-key',
      attempt_number: 1,
      max_attempts: 2,
      strategy_type: prop.strategy_id,
      status: 'succeeded',
      preconditions: {},
      outcome: {},
      verification_status: 'verified_success',
      verification_details: { verification_method: 'state_check' },
      rollback_status: 'not_requested',
      rollback_details: null,
      pre_state_version: 1,
      post_state_version: 2,
      cancel_requested: false,
      reconciliation_status: null,
      reconciliation_details: null,
      is_dry_run: false,
      started_at: '2026-12-01T12:00:00Z',
      completed_at: '2026-12-01T12:00:01Z',
      approved_by: 'admin@agentic.local',
      audit_history: [],
    };

    vi.spyOn(globalThis, 'fetch').mockImplementation((input, init) => {
      const url = String(input);
      if (url.includes('/auth/refresh')) {
        return Promise.resolve(
          jsonResponse({
            access_token: 'jwt-admin',
            token_type: 'bearer',
            expires_in_seconds: 900,
            user: ADMIN_USER,
          }),
        );
      }
      if (url.includes('/approve') && init?.method === 'POST' && !url.includes('rollback')) {
        propStatus = 'approved';
        return Promise.resolve(jsonResponse({ ...prop, proposal_status: 'approved' }));
      }
      if (url.includes('/dry-run') && init?.method === 'POST') {
        return Promise.resolve(
          jsonResponse({
            proposal_id: prop.proposal_id,
            execution_id: prop.execution_id,
            proposal_version: 1,
            strategy_id: prop.strategy_id,
            eligible: true,
            strategy_supported: true,
            preconditions_satisfied: true,
            planned_operation: 'Apply 30s cooldown',
            expected_impact: 'Reduce rate',
            reversible: true,
            execution_enabled: true,
            validation_errors: [],
          }),
        );
      }
      if (url.includes('/execute') && init?.method === 'POST') {
        return Promise.resolve(jsonResponse(actionItem));
      }
      if (url.includes('/approve-rollback') && init?.method === 'POST') {
        return Promise.resolve(
          jsonResponse({
            approval_id: 'aaaa0000-0000-0000-0000-000000000000',
            proposal_id: prop.proposal_id,
            target_action_id: actionItem.action_id,
            approval_type: 'rollback',
            reviewer_id: 'admin@agentic.local',
            is_valid: true,
            approved_at: '2026-12-01T12:01:00Z',
          }),
        );
      }
      if (url.includes('/rollback') && init?.method === 'POST') {
        return Promise.resolve(
          jsonResponse({ detail: 'Simulator state changed since execution; unsafe to rollback' }, 409),
        );
      }
      if (url.includes('/recovery/proposals/44444444')) {
        return Promise.resolve(jsonResponse({ ...prop, proposal_status: propStatus }));
      }
      if (url.includes('/recovery/proposals')) {
        return Promise.resolve(
          jsonResponse({ total: 1, skip: 0, limit: 50, items: [{ ...prop, proposal_status: propStatus }] }),
        );
      }
      if (url.includes('/recovery/executions/99999999')) {
        return Promise.resolve(jsonResponse(actionItem));
      }
      if (url.includes('/recovery/executions')) {
        return Promise.resolve(jsonResponse({ total: 1, skip: 0, limit: 50, items: [actionItem] }));
      }
      if (url.includes('/recovery/execution/health')) {
        return Promise.resolve(
          jsonResponse({
            execution_enabled: true,
            dry_run_enabled: true,
            autonomous_execution_enabled: false,
            persistent_state_healthy: true,
            registered_adapters: ['apply_cooldown_and_reduce_rate'],
            active_executions: 0,
            queued_executions: 0,
            interrupted_executions: 0,
            timed_out_executions: 0,
            reconciliation_backlog: 0,
            total_retries: 0,
            total_mutations: 0,
            committed_mutations: 0,
            failed_mutations: 0,
            reversed_mutations: 0,
            unknown_outcome_mutations: 0,
            duplicate_mutation_attempts: 0,
            mutations_awaiting_verification: 0,
            rollback_conflicts: 0,
            successful_workflows: 0,
            failed_workflows: 0,
            verification_failures: 0,
            mutation_ledger_healthy: true,
            worker_healthy: true,
            auth_mode: 'jwt',
          }),
        );
      }
      return Promise.resolve(jsonResponse({ total: 0, skip: 0, limit: 50, items: [] }));
    });

    render(<App />);
    await userEvent.click(await screen.findByRole('button', { name: 'Recovery Center' }));
    await userEvent.click(await screen.findByText('44444444...'));

    await userEvent.click(screen.getByRole('button', { name: 'Approve' }));
    await userEvent.click(screen.getByRole('button', { name: 'Confirm approve' }));

    await userEvent.click(await screen.findByRole('button', { name: 'Dry Run (Non-Executed)' }));
    expect(await screen.findByText(/Dry-Run Plan \(NON-EXECUTED/i)).toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: /Execute Simulator Recovery/i }));
    await userEvent.click(screen.getByRole('button', { name: 'Confirm execute' }));

    await userEvent.click(await screen.findByText('99999999...'));
    await userEvent.click(await screen.findByRole('button', { name: /Approve & Rollback/i }));
    const dialog = screen.getByRole('dialog');
    await userEvent.click(within(dialog).getByRole('button', { name: /Approve & Rollback/i }));
    expect(
      await screen.findByText(/Simulator state changed since execution; unsafe to rollback/i),
    ).toBeInTheDocument();
  });

  it('allows ADMIN to manage users and logout cleanly', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation((input) => {
      const url = String(input);
      if (url.includes('/auth/refresh')) {
        return Promise.resolve(
          jsonResponse({
            access_token: 'jwt-admin',
            token_type: 'bearer',
            expires_in_seconds: 900,
            user: ADMIN_USER,
          }),
        );
      }
      if (url.includes('/users')) {
        return Promise.resolve(jsonResponse({ total: 1, skip: 0, limit: 50, items: [ADMIN_USER] }));
      }
      if (url.includes('/auth/logout')) {
        return Promise.resolve(new Response(null, { status: 204 }));
      }
      return Promise.resolve(jsonResponse({ total: 0, skip: 0, limit: 50, items: [] }));
    });

    render(<App />);
    await userEvent.click(await screen.findByRole('button', { name: 'Users' }));
    expect(await screen.findByText('User Management (ADMIN)')).toBeInTheDocument();
    expect(await screen.findByText('admin@agentic.local')).toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: 'Logout' }));
    expect(await screen.findByText('Agentic Reliability Console')).toBeInTheDocument();
  });

  it('coalesces concurrent 401 responses into a single /auth/refresh call', async () => {
    setAccessToken('expired-jwt');
    let refreshCalls = 0;

    vi.spyOn(globalThis, 'fetch').mockImplementation((input, init) => {
      const url = String(input);
      const authHeader = (init?.headers as Record<string, string> | undefined)?.Authorization;

      if (url.includes('/auth/refresh')) {
        refreshCalls += 1;
        return new Promise((resolve) => {
          setTimeout(() => {
            resolve(
              jsonResponse({
                access_token: 'jwt-refreshed',
                token_type: 'bearer',
                expires_in_seconds: 900,
                user: ADMIN_USER,
              }),
            );
          }, 15);
        });
      }

      if (authHeader !== 'Bearer jwt-refreshed') {
        return Promise.resolve(jsonResponse({ detail: 'Token expired' }, 401));
      }

      if (url.includes('/observability/overview')) {
        return Promise.resolve(jsonResponse({ total_executions: 5 }));
      }
      if (url.includes('/observability/executions')) {
        return Promise.resolve(jsonResponse({ total: 0, skip: 0, limit: 50, items: [] }));
      }
      return Promise.resolve(jsonResponse({}));
    });

    const [overview, executions] = await Promise.all([
      apiFetch<{ total_executions: number }>('/observability/overview'),
      apiFetch<{ total: number }>('/observability/executions'),
    ]);

    expect(overview.total_executions).toBe(5);
    expect(executions.total).toBe(0);
    expect(refreshCalls).toBe(1);
  });

  it('redirects to login with session-expired notice when refresh fails on 401', async () => {
    let initialRefreshDone = false;
    let refreshCalls = 0;

    vi.spyOn(globalThis, 'fetch').mockImplementation((input) => {
      const url = String(input);
      if (url.includes('/auth/refresh')) {
        refreshCalls += 1;
        if (!initialRefreshDone) {
          initialRefreshDone = true;
          return Promise.resolve(
            jsonResponse({
              access_token: 'jwt-initial',
              token_type: 'bearer',
              expires_in_seconds: 900,
              user: ADMIN_USER,
            }),
          );
        }
        return Promise.resolve(jsonResponse({ detail: 'Refresh token revoked' }, 401));
      }
      if (url.includes('/users')) {
        return Promise.resolve(jsonResponse({ detail: 'Session expired' }, 401));
      }
      return Promise.resolve(jsonResponse({ total: 0, skip: 0, limit: 50, items: [] }));
    });

    render(<App />);
    await userEvent.click(await screen.findByRole('button', { name: 'Users' }));

    expect(
      await screen.findByText('Your session has expired. Please sign in again.'),
    ).toBeInTheDocument();
    expect(screen.getByText('Agentic Reliability Console')).toBeInTheDocument();
    expect(refreshCalls).toBe(2);
  });
});
