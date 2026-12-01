import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from '../App';

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('Recovery Operations Dashboard', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('renders overview metrics and handles backend downtime gracefully', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation((input) => {
      const url = String(input);
      if (url.includes('/observability/infrastructure')) {
        return Promise.resolve(
          jsonResponse({
            status: 'healthy',
            postgres_healthy: true,
            redis_healthy: true,
            stream_length: 4,
            pending_messages: 0,
          }),
        );
      }
      if (url.includes('/observability/overview')) {
        return Promise.resolve(
          jsonResponse({
            total_executions: 12,
            running_executions: 1,
            succeeded_executions: 9,
            failed_executions: 2,
            failure_rate: 0.16,
            avg_duration_ms: 420,
            total_telemetry_events: 80,
            total_predictions: 10,
            total_rca_reports: 3,
            total_recovery_actions: 2,
          }),
        );
      }
      if (url.includes('/observability/executions')) {
        return Promise.resolve(
          jsonResponse({
            total: 12,
            succeeded: 9,
            failed: 2,
            timeout: 0,
            running: 1,
            pending: 0,
            cancelled: 0,
            success_rate: 0.75,
            failure_rate: 0.17,
          }),
        );
      }
      if (url.includes('/observability/latency')) {
        return Promise.resolve(
          jsonResponse({
            sample_count: 12,
            min_ms: 100,
            p50_ms: 350,
            p95_ms: 900,
            p99_ms: 1200,
            max_ms: 1300,
            avg_ms: 420,
          }),
        );
      }
      if (url.includes('/predictions/shadow/overview')) {
        return Promise.resolve(
          jsonResponse({
            total_predictions: 10,
            alert_count: 2,
            alert_rate: 0.2,
            avg_risk_probability: 0.41,
            model_version: 'checkpoint-xgb-b-v1.0.0',
            threshold: 0.58,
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
            registered_adapters: ['apply_cooldown_and_reduce_rate'],
            active_executions: 0,
            queued_executions: 0,
            interrupted_executions: 0,
            timed_out_executions: 0,
            reconciliation_backlog: 0,
            total_retries: 0,
            total_mutations: 2,
            committed_mutations: 1,
            failed_mutations: 0,
            reversed_mutations: 1,
            unknown_outcome_mutations: 0,
            duplicate_mutation_attempts: 0,
            mutations_awaiting_verification: 0,
            rollback_conflicts: 0,
            successful_workflows: 2,
            failed_workflows: 0,
            verification_failures: 0,
            mutation_ledger_healthy: true,
            worker_healthy: true,
            auth_mode: 'development_header_or_jwt',
          }),
        );
      }
      return Promise.resolve(jsonResponse({ total: 0, skip: 0, limit: 50, items: [] }));
    });

    render(<App />);
    expect(await screen.findByText('Operations Overview')).toBeInTheDocument();
    expect(await screen.findByText('12')).toBeInTheDocument();
    expect(screen.getByText('API Connected')).toBeInTheDocument();

    // Navigate to System Health and verify kill switch
    await userEvent.click(screen.getByRole('button', { name: 'System Health' }));
    expect(
      await screen.findByText('Execution Kill Switch (Read-Only Backend Configuration)'),
    ).toBeInTheDocument();
    expect(screen.getByText('recovery_execution_enabled')).toBeInTheDocument();
    expect(screen.getByText('autonomous_execution_enabled')).toBeInTheDocument();

    fetchMock.mockRestore();
  });

  it('displays error banner when backend is unavailable', async () => {
    vi.spyOn(globalThis, 'fetch').mockRejectedValue(new TypeError('Failed to fetch'));
    render(<App />);
    expect(await screen.findByRole('alert')).toHaveTextContent('Backend API unreachable');
    expect(await screen.findByText('API Offline')).toBeInTheDocument();
  });

  it('blocks CRITICAL proposal execution and enforces confirmation on approval & dry-run', async () => {
    const criticalProp = {
      proposal_id: '11111111-1111-1111-1111-111111111111',
      execution_id: '22222222-2222-2222-2222-222222222222',
      rca_report_id: '33333333-3333-3333-3333-333333333333',
      strategy_id: 'apply_cooldown_and_reduce_rate',
      strategy_name: 'Apply Cooldown',
      risk_level: 'CRITICAL',
      risk_score: 0.95,
      proposal_status: 'pending_approval',
      proposal_version: 1,
      content_hash: 'abc123def456',
      reason: 'Rate limit exceeded',
      expected_benefit: 'Stabilize requests',
      potential_side_effects: 'Temporary slowdown',
      preconditions: ['Execution rate-limited'],
      risk_factors: {},
      supporting_evidence: [],
      reviewer_id: null,
      decision_reason: null,
      expires_at: null,
      created_at: '2026-12-01T12:00:00Z',
      updated_at: '2026-12-01T12:00:00Z',
      audit_history: [],
    };

    vi.spyOn(globalThis, 'fetch').mockImplementation((input) => {
      const url = String(input);
      if (url.includes('/recovery/proposals/11111111')) {
        return Promise.resolve(jsonResponse(criticalProp));
      }
      if (url.includes('/recovery/proposals')) {
        return Promise.resolve(jsonResponse({ total: 1, skip: 0, limit: 50, items: [criticalProp] }));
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
            auth_mode: 'development_header_or_jwt',
          }),
        );
      }
      return Promise.resolve(jsonResponse({ total: 0, skip: 0, limit: 50, items: [] }));
    });

    render(<App />);
    await userEvent.click(screen.getByRole('button', { name: 'Recovery Center' }));
    const row = await screen.findByText('11111111...');
    await userEvent.click(row);

    expect(
      await screen.findByText(/CRITICAL risk proposal is permanently blocked/i),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: /Execute Simulator Recovery/i }),
    ).toBeDisabled();
  });

  it('renders empty state for Mutation Ledger and Audit Logs and supports predictions display', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation((input) => {
      const url = String(input);
      if (url.includes('/predictions/shadow?') || url.endsWith('/predictions/shadow')) {
        return Promise.resolve(
          jsonResponse({
            total: 1,
            skip: 0,
            limit: 50,
            items: [
              {
                prediction_id: 'aaaa1111-1111-1111-1111-111111111111',
                execution_id: 'bbbb2222-2222-2222-2222-222222222222',
                checkpoint_policy: 'mid_50pct',
                model_version: 'checkpoint-xgb-b-v1.0.0',
                feature_schema_version: '1.0.0',
                risk_probability: 0.742,
                threshold: 0.58,
                is_alert: true,
                predicted_at: '2026-12-01T12:00:00Z',
                execution_status: 'running',
              },
            ],
          }),
        );
      }
      return Promise.resolve(jsonResponse({ total: 0, skip: 0, limit: 50, items: [] }));
    });

    render(<App />);
    await userEvent.click(screen.getByRole('button', { name: 'Predictions' }));
    expect(await screen.findByText('predicted_risk')).toBeInTheDocument();
    expect(screen.getByText('0.742 / 0.58')).toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: 'Mutation Ledger' }));
    expect(await screen.findByText('No simulator mutations recorded')).toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: 'Audit Logs' }));
    expect(await screen.findByText('No audit events recorded')).toBeInTheDocument();
  });

  it('supports approval, dry-run, and execution confirmation when kill switch is enabled', async () => {
    let status = 'pending_approval';
    const prop = {
      proposal_id: '44444444-4444-4444-4444-444444444444',
      execution_id: '55555555-5555-5555-5555-555555555555',
      rca_report_id: '66666666-6666-6666-6666-666666666666',
      strategy_id: 'apply_cooldown_and_reduce_rate',
      strategy_name: 'Apply Cooldown',
      risk_level: 'HIGH',
      risk_score: 0.72,
      proposal_status: status,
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

    vi.spyOn(globalThis, 'fetch').mockImplementation((input, init) => {
      const url = String(input);
      if (url.includes('/approve') && init?.method === 'POST') {
        status = 'approved';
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
        return Promise.resolve(
          jsonResponse({
            action_id: '77777777-7777-7777-7777-777777777777',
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
            verification_details: {},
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
            approved_by: 'alice.sre',
          }),
        );
      }
      if (url.includes('/recovery/proposals/44444444')) {
        return Promise.resolve(jsonResponse({ ...prop, proposal_status: status }));
      }
      if (url.includes('/recovery/proposals')) {
        return Promise.resolve(
          jsonResponse({ total: 1, skip: 0, limit: 50, items: [{ ...prop, proposal_status: status }] }),
        );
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
            auth_mode: 'development_header_or_jwt',
          }),
        );
      }
      return Promise.resolve(jsonResponse({ total: 0, skip: 0, limit: 50, items: [] }));
    });

    render(<App />);
    await userEvent.click(screen.getByRole('button', { name: 'Recovery Center' }));
    await userEvent.click(await screen.findByText('44444444...'));

    expect(await screen.findByText(/HIGH risk proposal/i)).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Approve' }));
    await userEvent.click(screen.getByRole('button', { name: 'Confirm approve' }));

    await userEvent.click(await screen.findByRole('button', { name: 'Dry Run (Non-Executed)' }));
    expect(await screen.findByText(/Dry-Run Plan \(NON-EXECUTED/i)).toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: /Execute Simulator Recovery/i }));
    await userEvent.click(screen.getByRole('button', { name: 'Confirm execute' }));
    expect(await screen.findByText(/Execution finished with status: succeeded/i)).toBeInTheDocument();
  });

  it('supports rejection workflow and rollback conflict handling', async () => {
    const actionItem = {
      action_id: '99999999-9999-9999-9999-999999999999',
      execution_id: '55555555-5555-5555-5555-555555555555',
      proposal_id: '44444444-4444-4444-4444-444444444444',
      proposal_version: 1,
      approved_content_hash: 'hash-1234',
      approval_id: '88888888-8888-8888-8888-888888888888',
      idempotency_key: 'ui-key',
      attempt_number: 1,
      max_attempts: 2,
      strategy_type: 'apply_cooldown_and_reduce_rate',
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
      approved_by: 'alice.sre',
      audit_history: [],
    };

    vi.spyOn(globalThis, 'fetch').mockImplementation((input, init) => {
      const url = String(input);
      if (url.includes('/approve-rollback') && init?.method === 'POST') {
        return Promise.resolve(
          jsonResponse({
            approval_id: 'aaaa0000-0000-0000-0000-000000000000',
            proposal_id: actionItem.proposal_id,
            target_action_id: actionItem.action_id,
            approval_type: 'rollback',
            reviewer_id: 'alice.sre',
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
      if (url.includes('/recovery/executions/99999999')) {
        return Promise.resolve(jsonResponse(actionItem));
      }
      if (url.includes('/recovery/executions')) {
        return Promise.resolve(jsonResponse({ total: 1, skip: 0, limit: 50, items: [actionItem] }));
      }
      return Promise.resolve(jsonResponse({ total: 0, skip: 0, limit: 50, items: [] }));
    });

    render(<App />);
    await userEvent.click(screen.getByRole('button', { name: 'Execution History' }));
    await userEvent.click(await screen.findByText('99999999...'));
    expect(await screen.findByText('Verification Panel')).toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: /Approve & Rollback/i }));
    const dialog = screen.getByRole('dialog');
    await userEvent.click(within(dialog).getByRole('button', { name: /Approve & Rollback/i }));
    expect(
      await screen.findByText(/Simulator state changed since execution; unsafe to rollback/i),
    ).toBeInTheDocument();
  });
});
