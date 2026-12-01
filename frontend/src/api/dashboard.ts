import { apiFetch } from './client';
import type {
  AuditLogListResponse,
  DryRunPlanResponse,
  ExecutionCountsResponse,
  ExecutionDetailResponse,
  ExecutionResponse,
  InfrastructureHealthResponse,
  LatencyPercentilesResponse,
  PlatformOverviewResponse,
  RcaHealthResponse,
  RcaListResponse,
  RcaReportResponse,
  ReconciliationResponse,
  RecoveryActionDetailResponse,
  RecoveryActionExecutionResponse,
  RecoveryActionListResponse,
  RecoveryExecutionHealthResponse,
  RecoveryProposalDetailResponse,
  RecoveryProposalListResponse,
  RecoveryProposalResponse,
  RollbackApprovalResponse,
  ShadowPredictionHealthResponse,
  ShadowPredictionListResponse,
  ShadowPredictionOverviewResponse,
  SimulateExecutionResponse,
  SimulatorMutationListResponse,
  TelemetryEventResponse,
} from '../types/api';

function qs(params: Record<string, string | number | boolean | undefined>): string {
  const entries = Object.entries(params).filter(([, v]) => v !== undefined && v !== '');
  if (entries.length === 0) return '';
  const search = new URLSearchParams();
  for (const [k, v] of entries) {
    search.set(k, String(v));
  }
  return `?${search.toString()}`;
}

export const dashboardApi = {
  getPlatformOverview: (signal?: AbortSignal) =>
    apiFetch<PlatformOverviewResponse>('/observability/overview', { signal }),

  getExecutionCounts: (signal?: AbortSignal) =>
    apiFetch<ExecutionCountsResponse>('/observability/executions', { signal }),

  getLatencyPercentiles: (signal?: AbortSignal) =>
    apiFetch<LatencyPercentilesResponse>('/observability/latency', { signal }),

  getInfrastructureHealth: (signal?: AbortSignal) =>
    apiFetch<InfrastructureHealthResponse>('/observability/infrastructure', { signal }),

  listExecutions: (
    params: { limit?: number; offset?: number; status?: string; failure_category?: string } = {},
    signal?: AbortSignal,
  ) => apiFetch<ExecutionResponse[]>(`/executions${qs(params)}`, { signal }),

  getExecutionDetail: (executionId: string, signal?: AbortSignal) =>
    apiFetch<ExecutionDetailResponse>(`/executions/${executionId}`, { signal }),

  getExecutionTelemetry: (executionId: string, signal?: AbortSignal) =>
    apiFetch<TelemetryEventResponse[]>(`/executions/${executionId}/telemetry`, { signal }),

  simulateExecution: (
    scenario: string,
    seed?: number,
    reviewerId?: string,
  ) =>
    apiFetch<SimulateExecutionResponse>('/executions/simulate', {
      method: 'POST',
      body: { scenario, seed, persist_to_db: true, publish_to_stream: true },
      reviewerId,
    }),

  getShadowOverview: (signal?: AbortSignal) =>
    apiFetch<ShadowPredictionOverviewResponse>('/predictions/shadow/overview', { signal }),

  getShadowHealth: (signal?: AbortSignal) =>
    apiFetch<ShadowPredictionHealthResponse>('/predictions/shadow/health', { signal }),

  listShadowPredictions: (
    params: { skip?: number; limit?: number; is_alert?: boolean } = {},
    signal?: AbortSignal,
  ) => apiFetch<ShadowPredictionListResponse>(`/predictions/shadow${qs(params)}`, { signal }),

  getRcaHealth: (signal?: AbortSignal) =>
    apiFetch<RcaHealthResponse>('/rca/health', { signal }),

  listRcaReports: (
    params: {
      skip?: number;
      limit?: number;
      analysis_type?: string;
      rca_status?: string;
      severity?: string;
      failure_type?: string;
    } = {},
    signal?: AbortSignal,
  ) => apiFetch<RcaListResponse>(`/rca${qs(params)}`, { signal }),

  getRcaReport: (rcaId: string, signal?: AbortSignal) =>
    apiFetch<RcaReportResponse>(`/rca/${rcaId}`, { signal }),

  enqueueRcaForExecution: (executionId: string, reviewerId?: string) =>
    apiFetch<{ execution_id: string; status: string }>(`/rca/executions/${executionId}`, {
      method: 'POST',
      reviewerId,
    }),

  listProposals: (
    params: {
      skip?: number;
      limit?: number;
      proposal_status?: string;
      risk_level?: string;
      strategy_id?: string;
    } = {},
    signal?: AbortSignal,
  ) => apiFetch<RecoveryProposalListResponse>(`/recovery/proposals${qs(params)}`, { signal }),

  createProposal: (rcaReportId: string, reviewerId: string) =>
    apiFetch<RecoveryProposalResponse>('/recovery/proposals', {
      method: 'POST',
      body: { rca_report_id: rcaReportId },
      reviewerId,
    }),

  getProposalDetail: (proposalId: string, signal?: AbortSignal) =>
    apiFetch<RecoveryProposalDetailResponse>(`/recovery/proposals/${proposalId}`, { signal }),

  approveProposal: (
    proposalId: string,
    proposalVersion: number,
    decisionReason: string,
    reviewerId: string,
  ) =>
    apiFetch<RecoveryProposalResponse>(`/recovery/proposals/${proposalId}/approve`, {
      method: 'POST',
      body: { proposal_version: proposalVersion, decision_reason: decisionReason },
      reviewerId,
    }),

  rejectProposal: (
    proposalId: string,
    proposalVersion: number,
    decisionReason: string,
    reviewerId: string,
  ) =>
    apiFetch<RecoveryProposalResponse>(`/recovery/proposals/${proposalId}/reject`, {
      method: 'POST',
      body: { proposal_version: proposalVersion, decision_reason: decisionReason },
      reviewerId,
    }),

  cancelProposal: (proposalId: string, reviewerId: string) =>
    apiFetch<RecoveryProposalResponse>(`/recovery/proposals/${proposalId}/cancel`, {
      method: 'POST',
      reviewerId,
    }),

  dryRunProposal: (proposalId: string, reviewerId: string) =>
    apiFetch<DryRunPlanResponse>(`/recovery/proposals/${proposalId}/dry-run`, {
      method: 'POST',
      body: {},
      reviewerId,
    }),

  executeProposal: (proposalId: string, idempotencyKey: string, reviewerId: string) =>
    apiFetch<RecoveryActionExecutionResponse>(`/recovery/proposals/${proposalId}/execute`, {
      method: 'POST',
      body: { idempotency_key: idempotencyKey },
      reviewerId,
    }),

  listRecoveryExecutions: (
    params: { skip?: number; limit?: number; action_status?: string } = {},
    signal?: AbortSignal,
  ) => apiFetch<RecoveryActionListResponse>(`/recovery/executions${qs(params)}`, { signal }),

  getRecoveryExecutionDetail: (actionId: string, signal?: AbortSignal) =>
    apiFetch<RecoveryActionDetailResponse>(`/recovery/executions/${actionId}`, { signal }),

  approveRollback: (actionId: string, reason: string, reviewerId: string) =>
    apiFetch<RollbackApprovalResponse>(`/recovery/executions/${actionId}/approve-rollback`, {
      method: 'POST',
      body: { reason },
      reviewerId,
    }),

  rollbackExecution: (actionId: string, reason: string, reviewerId: string) =>
    apiFetch<RecoveryActionExecutionResponse>(`/recovery/executions/${actionId}/rollback`, {
      method: 'POST',
      body: { reason },
      reviewerId,
    }),

  reconcileExecution: (actionId: string, reviewerId: string) =>
    apiFetch<ReconciliationResponse>(`/recovery/executions/${actionId}/reconcile`, {
      method: 'POST',
      reviewerId,
    }),

  getRecoveryExecutionHealth: (signal?: AbortSignal) =>
    apiFetch<RecoveryExecutionHealthResponse>('/recovery/execution/health', { signal }),

  listMutations: (
    params: { skip?: number; limit?: number; mutation_status?: string } = {},
    signal?: AbortSignal,
  ) => apiFetch<SimulatorMutationListResponse>(`/recovery/mutations${qs(params)}`, { signal }),

  listAuditLogs: (
    params: { skip?: number; limit?: number; actor?: string; action?: string; entity_type?: string } = {},
    signal?: AbortSignal,
  ) => apiFetch<AuditLogListResponse>(`/recovery/audit-logs${qs(params)}`, { signal }),
};

