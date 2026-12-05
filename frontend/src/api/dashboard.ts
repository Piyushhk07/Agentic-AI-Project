import { apiFetch, setAccessToken } from './client';
import type {
  AuditLogListResponse,
  AuthUser,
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
  TokenResponse,
  UserListResponse,
  UserRole,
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

let refreshSessionInFlight: Promise<TokenResponse> | null = null;

export const dashboardApi = {
  login: async (email: string, password: string): Promise<TokenResponse> => {
    const res = await apiFetch<TokenResponse>('/auth/login', {
      method: 'POST',
      body: { email, password },
      skipAuthRefresh: true,
    });
    setAccessToken(res.access_token);
    return res;
  },

  refreshSession: async (): Promise<TokenResponse> => {
    if (refreshSessionInFlight) {
      return refreshSessionInFlight;
    }
    refreshSessionInFlight = (async () => {
      try {
        const res = await apiFetch<TokenResponse>('/auth/refresh', {
          method: 'POST',
          skipAuthRefresh: true,
        });
        setAccessToken(res.access_token);
        return res;
      } finally {
        refreshSessionInFlight = null;
      }
    })();
    return refreshSessionInFlight;
  },

  logout: async (): Promise<void> => {
    try {
      await apiFetch<void>('/auth/logout', { method: 'POST', skipAuthRefresh: true });
    } finally {
      setAccessToken(null);
    }
  },

  getMe: (signal?: AbortSignal) => apiFetch<AuthUser>('/auth/me', { signal }),

  listUsers: (
    params: { skip?: number; limit?: number; search?: string } = {},
    signal?: AbortSignal,
  ) => apiFetch<UserListResponse>(`/users${qs(params)}`, { signal }),

  createUser: (payload: {
    email: string;
    password: string;
    display_name: string;
    role: UserRole;
  }) => apiFetch<AuthUser>('/users', { method: 'POST', body: payload }),

  updateUserRole: (userId: string, role: UserRole, reason?: string) =>
    apiFetch<AuthUser>(`/users/${userId}/role`, {
      method: 'PATCH',
      body: { role, reason },
    }),

  updateUserStatus: (userId: string, account_status: 'active' | 'disabled' | 'locked', reason?: string) =>
    apiFetch<AuthUser>(`/users/${userId}/status`, {
      method: 'PATCH',
      body: { account_status, reason },
    }),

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

  simulateExecution: (scenario: string, seed?: number) =>
    apiFetch<SimulateExecutionResponse>('/executions/simulate', {
      method: 'POST',
      body: { scenario, seed, persist_to_db: true, publish_to_stream: true },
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

  enqueueRcaForExecution: (executionId: string) =>
    apiFetch<{ execution_id: string; status: string }>(`/rca/executions/${executionId}`, {
      method: 'POST',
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

  createProposal: (rcaReportId: string) =>
    apiFetch<RecoveryProposalResponse>('/recovery/proposals', {
      method: 'POST',
      body: { rca_report_id: rcaReportId },
    }),

  getProposalDetail: (proposalId: string, signal?: AbortSignal) =>
    apiFetch<RecoveryProposalDetailResponse>(`/recovery/proposals/${proposalId}`, { signal }),

  approveProposal: (
    proposalId: string,
    proposalVersion: number,
    decisionReason: string,
  ) =>
    apiFetch<RecoveryProposalResponse>(`/recovery/proposals/${proposalId}/approve`, {
      method: 'POST',
      body: { proposal_version: proposalVersion, decision_reason: decisionReason },
    }),

  rejectProposal: (
    proposalId: string,
    proposalVersion: number,
    decisionReason: string,
  ) =>
    apiFetch<RecoveryProposalResponse>(`/recovery/proposals/${proposalId}/reject`, {
      method: 'POST',
      body: { proposal_version: proposalVersion, decision_reason: decisionReason },
    }),

  cancelProposal: (proposalId: string, proposalVersion: number) =>
    apiFetch<RecoveryProposalResponse>(`/recovery/proposals/${proposalId}/cancel`, {
      method: 'POST',
      body: { proposal_version: proposalVersion },
    }),

  dryRunProposal: (proposalId: string) =>
    apiFetch<DryRunPlanResponse>(`/recovery/proposals/${proposalId}/dry-run`, {
      method: 'POST',
      body: {},
    }),

  executeProposal: (proposalId: string, idempotencyKey: string) =>
    apiFetch<RecoveryActionExecutionResponse>(`/recovery/proposals/${proposalId}/execute`, {
      method: 'POST',
      body: { idempotency_key: idempotencyKey },
    }),

  listRecoveryExecutions: (
    params: { skip?: number; limit?: number; action_status?: string } = {},
    signal?: AbortSignal,
  ) => apiFetch<RecoveryActionListResponse>(`/recovery/executions${qs(params)}`, { signal }),

  getRecoveryExecutionDetail: (actionId: string, signal?: AbortSignal) =>
    apiFetch<RecoveryActionDetailResponse>(`/recovery/executions/${actionId}`, { signal }),

  approveRollback: (actionId: string, reason: string) =>
    apiFetch<RollbackApprovalResponse>(`/recovery/executions/${actionId}/approve-rollback`, {
      method: 'POST',
      body: { reason },
    }),

  rollbackExecution: (actionId: string, reason: string) =>
    apiFetch<RecoveryActionExecutionResponse>(`/recovery/executions/${actionId}/rollback`, {
      method: 'POST',
      body: { reason },
    }),

  reconcileExecution: (actionId: string) =>
    apiFetch<ReconciliationResponse>(`/recovery/executions/${actionId}/reconcile`, {
      method: 'POST',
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
