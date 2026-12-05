// Incident detail types (docs/API.md "GET /api/incidents/{id}" and the objects it embeds).
// Fields that a later phase adds are optional: the client must tolerate their absence.

export type Severity = 'critical' | 'high' | 'medium' | 'low' | 'warning' | 'info' | string
export type IncidentState =
  | 'OPEN'
  | 'INVESTIGATING'
  | 'DIAGNOSED'
  | 'AWAITING_APPROVAL'
  | 'REMEDIATING'
  | 'VERIFYING'
  | 'RESOLVED'
  | 'ESCALATED'
  | 'FAILED'
  | string
export type RiskTier = 'T0' | 'T1' | 'T2' | 'T3' | string

export type TimelineKind =
  | 'detected'
  | 'correlated'
  | 'investigating'
  | 'diagnosed'
  | 'planned'
  | 'approval_requested'
  | 'approved'
  | 'rejected'
  | 'approval_expired'
  | 'executed'
  | 'verifying'
  | 'verified'
  | 'verification_failed'
  | 'undone'
  | 'resolved'
  | 'escalated'
  | 'security_flag'

export interface TimelineEntry {
  ts: string
  kind: TimelineKind | string
  message: string
  ref?: string | null
}

export interface RootCandidate {
  service: string
  rank: number
  score: number
  reasons: string[]
}

export interface Anomaly {
  id: string
  service: string
  signal: string
  detector: string
  kind: 'observed' | 'predicted' | string
  value: number
  score: number
  severity: string
  eta_s?: number | null
  /** predicted only (Phase 9): when the limit is expected to be reached */
  exhausts_at?: string | null
  explanation?: string
  started_at: string
  ended_at?: string | null
}

/** Phase 9: the predicted resource exhaustion behind the incident (`prediction` in the detail). */
export interface Prediction {
  anomaly_id: string
  service: string
  signal: string
  resource: string
  status: 'active' | 'averted' | 'exhausted' | 'cleared' | string
  eta_s: number | null
  exhausts_at: string
  remaining_s: number | null
  limit: number | null
  predicted_at: string
  explanation: string
  preempted_by: string | null
  preempted_action: string | null
  preempted_at: string | null
  margin_s: number | null
}

export type EvidenceKind = 'metric' | 'log' | 'event' | 'deploy' | 'graph' | 'kb' | 'runbook' | string

export interface Evidence {
  id: string
  kind: EvidenceKind
  source: string
  summary: string
  payload?: unknown
  captured_at: string
  quarantined: boolean
}

export interface Claim {
  text: string
  evidence_id: string
  entity?: string | null
  value?: number | null
  verified: boolean
  reason?: string | null
}

export interface Hypothesis {
  id: string
  rank: number
  root_service: string
  category: string
  explanation: string
  evidence_ids: string[]
  claims: Claim[]
  llm_confidence?: number | null
  grounding_score?: number | null
  heuristic_agreement?: number | null
  kb_match?: number | null
  final_confidence: number
  status: 'accepted' | 'rejected' | 'ungrounded' | string
}

export interface PlanStep {
  action_id: string
  params: Record<string, unknown>
  rationale?: string
}

/** Plan-time criterion: the catalog form (`value` like "1.2x baseline", D-006) or a resolved one. */
export interface SuccessCriterion {
  service?: string
  signal: string
  op: string
  threshold?: number | string
  value?: number | string
  window_s?: number
  label?: string
}

export interface SimulationChange {
  target: string
  field: string
  before: unknown
  after: unknown
}

export interface Simulation {
  changes: SimulationChange[]
  warnings: string[]
}

export interface Plan {
  id: string
  hypothesis_id?: string | null
  steps: PlanStep[]
  risk_tier: RiskTier
  policy_decision: 'auto' | 'approval' | 'deny' | string
  policy_reasons: string[]
  success_criteria?: SuccessCriterion[]
  simulation?: Simulation | null
}

export type ActionState =
  | 'pending'
  | 'approved'
  | 'executing'
  | 'succeeded'
  | 'failed'
  | 'undone'
  | 'denied'
  | string

export interface Action {
  id: string
  incident_id: string
  plan_id?: string | null
  action_id: string
  params: Record<string, unknown>
  risk_tier: RiskTier
  ticket_id?: string | null
  idempotency_key?: string
  state: ActionState
  origin: 'planner' | 'operator' | string
  started_at?: string | null
  finished_at?: string | null
  result?: unknown
  undo_of?: string | null
}

export interface ApprovalCard {
  what: { action_id: string; params: Record<string, unknown> }
  why: string
  evidence: { id: string; summary: string; verified: boolean }[]
  confidence: number
  risk_tier: RiskTier
  blast_radius: string[]
  expected_outcome: string
  rollback_plan: string
  simulation?: Simulation | null
  security_flag: boolean
}

export interface Approval {
  id: string
  incident_id: string
  action_id: string
  status: 'pending' | 'approved' | 'rejected' | 'expired' | string
  requested_at: string
  expires_at: string
  card: ApprovalCard
  decided_by: string | null
  decision: 'approve' | 'reject' | null | string
  reason: string | null
  decided_at: string | null
}

export interface VerificationCriterion {
  label: string
  target: number | string | null
  observed: number | string | null
  passed: boolean | null
}

/** `[iso timestamp, value]` */
export type Sample = [string, number]

export type VerificationOutcome = 'pending' | 'success' | 'failed' | 'worse' | string

export interface Verification {
  id: string
  action_id: string
  incident_id?: string
  window_s: number
  started_at: string
  finished_at?: string | null
  elapsed_s?: number
  criteria: VerificationCriterion[]
  /** keyed `service.signal` */
  samples: Record<string, Sample[]>
  /** `ts` plus `service.signal` → value (health may be a string such as "healthy") */
  pre_action?: Record<string, string | number | null> | null
  outcome: VerificationOutcome
}

export interface KbMatch {
  entry_id: string
  similarity: number
  incident_id?: string | null
  action_id?: string | null
  resolution_action_id?: string | null
  success_count: number
  failure_count: number
  label: string
}

export interface Feedback {
  rating: 'up' | 'down' | null
  comment?: string | null
  by?: string | null
  at?: string | null
}

export interface IncidentDetail {
  id: string
  title: string
  state: IncidentState
  severity: Severity
  priority_score?: number
  priority_breakdown?: Record<string, number>
  root_service?: string | null
  category?: string | null
  confidence?: number | null
  affected_services?: string[]
  opened_at: string
  resolved_at?: string | null
  mttd_s?: number | null
  mttr_s?: number | null
  degraded_mode?: boolean
  security_flag?: boolean
  attempts?: number
  tokens_used?: number
  llm_cost_usd?: number
  timeline?: TimelineEntry[]
  root_candidates?: RootCandidate[]
  anomalies?: Anomaly[]
  evidence?: Evidence[]
  hypotheses?: Hypothesis[]
  rca_status?: 'CONCLUSIVE' | 'INCONCLUSIVE' | string | null
  missing_information?: string[]
  plans?: Plan[]
  actions?: Action[]
  approvals?: Approval[]
  verifications?: Verification[]
  kb_match?: KbMatch | null
  feedback?: Feedback | null
  prediction?: Prediction | null
}

export interface TraceItem {
  seq: number
  ts: string
  agent: string
  step: string
  input_summary?: string | null
  output_summary?: string | null
  duration_ms?: number | null
  model?: string | null
  tokens_in?: number
  tokens_out?: number
  ok: boolean
  incident_id?: string
}
