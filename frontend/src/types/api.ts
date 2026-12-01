export interface PlatformOverviewResponse {
  total_executions: number;
  running_executions: number;
  succeeded_executions: number;
  failed_executions: number;
  failure_rate: number;
  avg_duration_ms: number | null;
  total_telemetry_events: number;
  total_predictions: number;
  total_rca_reports: number;
  total_recovery_actions: number;
}

export interface ExecutionCountsResponse {
  total: number;
  succeeded: number;
  failed: number;
  timeout: number;
  running: number;
  pending: number;
  cancelled: number;
  success_rate: number;
  failure_rate: number;
}

export interface LatencyPercentilesResponse {
  sample_count: number;
  min_ms: number | null;
  p50_ms: number | null;
  p95_ms: number | null;
  p99_ms: number | null;
  max_ms: number | null;
  avg_ms: number | null;
}

export interface InfrastructureHealthResponse {
  status: string;
  postgres_healthy: boolean;
  redis_healthy: boolean;
  stream_length: number;
  pending_messages: number;
}

export interface ExecutionResponse {
  execution_id: string;
  agent_id: string | null;
  status: string;
  task_description: string;
  started_at: string;
  completed_at: string | null;
  duration_ms: number | null;
  total_steps: number;
  failed_steps: number;
  failure_category: string | null;
  final_result: string | null;
}

export interface ExecutionStepResponse {
  step_id: string;
  execution_id: string;
  step_number: number;
  step_type: string;
  status: string;
  started_at: string;
  completed_at: string | null;
  duration_ms: number | null;
  error_message: string | null;
}

export interface ToolCallResponse {
  tool_call_id: string;
  step_id: string;
  execution_id: string;
  tool_name: string;
  status: string;
  latency_ms: number | null;
  error_type: string | null;
  error_message: string | null;
  called_at: string;
}

export interface ExecutionDetailResponse extends ExecutionResponse {
  steps: ExecutionStepResponse[];
  tool_calls: ToolCallResponse[];
}

export interface TelemetryEventResponse {
  event_id: string;
  execution_id: string;
  event_type: string;
  severity: string;
  payload: Record<string, unknown>;
  created_at: string;
}

export interface SimulateExecutionResponse {
  execution_id: string;
  scenario: string;
  status: string;
  total_steps: number;
  failed_steps: number;
  telemetry_events_persisted: number;
  telemetry_events_published: number;
}

export interface ShadowPredictionResponse {
  prediction_id: string;
  execution_id: string;
  checkpoint_policy: string;
  model_version: string;
  feature_schema_version: string;
  raw_probability?: number | null;
  calibrated_probability?: number | null;
  risk_probability?: number;
  threshold: number;
  alert_decision?: boolean;
  is_alert?: boolean;
  prediction_status?: string;
  checkpoint_timestamp?: string;
  predicted_at?: string;
  execution_status?: string | null;
}

export interface ShadowPredictionListResponse {
  total: number;
  skip: number;
  limit: number;
  items: ShadowPredictionResponse[];
}

export interface ShadowPredictionOverviewResponse {
  total_predictions: number;
  alert_count: number;
  alert_rate: number;
  avg_risk_probability: number | null;
  model_version: string;
  threshold: number;
}

export interface ShadowPredictionHealthResponse {
  enabled: boolean;
  model_available: boolean;
  model_version: string;
  feature_schema_version: string;
  threshold: number;
  worker_healthy: boolean;
  stream_length: number;
  pending_messages: number;
}

export interface RcaReportResponse {
  report_id: string;
  execution_id: string;
  prediction_id: string | null;
  checkpoint_policy: string | null;
  analysis_type: string;
  rca_status: string;
  failure_stage: string | null;
  failure_type: string;
  severity: string;
  root_cause: string;
  evidence: Array<Record<string, unknown>>;
  report_payload: Record<string, unknown>;
  confidence: number;
  analysis_method: string;
  llm_model: string | null;
  llm_assisted: boolean;
  evidence_cutoff_at: string | null;
  diagnosed_at: string;
}

export interface RcaListResponse {
  total: number;
  skip: number;
  limit: number;
  items: RcaReportResponse[];
}

export interface RcaHealthResponse {
  enabled: boolean;
  worker_healthy: boolean;
  ollama_available: boolean;
  pgvector_available: boolean;
  stream_length: number;
  pending_messages: number;
}

export interface AuditEventResponse {
  audit_id?: string;
  entity_type: string;
  entity_id: string;
  action: string;
  actor: string;
  previous_status?: string | null;
  new_status?: string | null;
  reason?: string | null;
  details: Record<string, unknown>;
  created_at: string;
}

export interface AuditLogListResponse {
  total: number;
  skip: number;
  limit: number;
  items: AuditEventResponse[];
}

export interface RecoveryProposalResponse {
  proposal_id: string;
  execution_id: string;
  rca_report_id: string;
  strategy_id: string;
  strategy_name: string;
  risk_level: 'LOW' | 'MEDIUM' | 'HIGH' | 'CRITICAL' | string;
  risk_score: number;
  proposal_status: string;
  proposal_version: number;
  content_hash: string;
  reason: string;
  expected_benefit: string;
  potential_side_effects: string;
  preconditions: string[];
  risk_factors: Record<string, unknown>;
  supporting_evidence: Array<Record<string, unknown>>;
  reviewer_id: string | null;
  decision_reason: string | null;
  expires_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface RecoveryProposalDetailResponse extends RecoveryProposalResponse {
  audit_history: AuditEventResponse[];
}

export interface RecoveryProposalListResponse {
  total: number;
  skip: number;
  limit: number;
  items: RecoveryProposalResponse[];
}

export interface DryRunPlanResponse {
  proposal_id: string;
  execution_id: string;
  proposal_version: number;
  strategy_id: string;
  eligible: boolean;
  strategy_supported: boolean;
  preconditions_satisfied: boolean;
  planned_operation: string;
  expected_impact: string;
  reversible: boolean;
  execution_enabled: boolean;
  validation_errors: string[];
}

export interface RecoveryActionExecutionResponse {
  action_id: string;
  execution_id: string;
  proposal_id: string | null;
  proposal_version: number | null;
  approved_content_hash: string | null;
  approval_id: string | null;
  idempotency_key: string | null;
  attempt_number: number;
  max_attempts: number;
  strategy_type: string;
  status: string;
  preconditions: Record<string, unknown>;
  outcome: Record<string, unknown> | null;
  verification_status: string | null;
  verification_details: Record<string, unknown> | null;
  rollback_status: string | null;
  rollback_details: Record<string, unknown> | null;
  pre_state_version: number | null;
  post_state_version: number | null;
  cancel_requested: boolean;
  reconciliation_status: string | null;
  reconciliation_details: Record<string, unknown> | null;
  is_dry_run: boolean;
  started_at: string;
  completed_at: string | null;
  approved_by: string | null;
}

export interface RecoveryActionDetailResponse extends RecoveryActionExecutionResponse {
  audit_history: AuditEventResponse[];
}

export interface RecoveryActionListResponse {
  total: number;
  skip: number;
  limit: number;
  items: RecoveryActionExecutionResponse[];
}

export interface RollbackApprovalResponse {
  approval_id: string;
  proposal_id: string;
  target_action_id: string | null;
  approval_type: string;
  reviewer_id: string;
  is_valid: boolean;
  approved_at: string;
}

export interface ReconciliationResponse {
  action_id: string;
  reconciliation_status: string;
  details: Record<string, unknown>;
}

export interface RecoveryExecutionHealthResponse {
  execution_enabled: boolean;
  dry_run_enabled: boolean;
  autonomous_execution_enabled: boolean;
  persistent_state_healthy: boolean;
  registered_adapters: string[];
  active_executions: number;
  queued_executions: number;
  interrupted_executions: number;
  timed_out_executions: number;
  reconciliation_backlog: number;
  total_retries: number;
  total_mutations: number;
  committed_mutations: number;
  failed_mutations: number;
  reversed_mutations: number;
  unknown_outcome_mutations: number;
  duplicate_mutation_attempts: number;
  mutations_awaiting_verification: number;
  rollback_conflicts: number;
  successful_workflows: number;
  failed_workflows: number;
  verification_failures: number;
  mutation_ledger_healthy: boolean;
  worker_healthy: boolean;
  auth_mode: string;
}

export interface SimulatorMutationSummaryResponse {
  mutation_id: string;
  recovery_action_id: string;
  attempt_id: string;
  proposal_id: string;
  proposal_version: number;
  simulator_execution_id: string;
  mutation_type: string;
  target_resource: string;
  pre_state_version: number;
  post_state_version: number;
  mutation_status: string;
  reversed_by_mutation_id: string | null;
  error_message: string | null;
  created_at: string;
  committed_at: string | null;
  reversed_at: string | null;
}

export interface SimulatorMutationListResponse {
  total: number;
  skip: number;
  limit: number;
  items: SimulatorMutationSummaryResponse[];
}

export type UserRole = 'ADMIN' | 'OPERATOR' | 'REVIEWER' | 'VIEWER';

export interface AuthUser {
  user_id: string;
  email: string;
  display_name: string;
  role: UserRole;
  account_status: string;
  created_at: string;
  updated_at: string;
  last_login_at: string | null;
  permissions: string[];
}

export interface TokenResponse {
  access_token: string;
  token_type: string;
  expires_in_seconds: number;
  user: AuthUser;
}

export interface UserListResponse {
  total: number;
  skip: number;
  limit: number;
  items: AuthUser[];
}
