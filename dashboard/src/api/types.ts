// API objects used by the list pages (docs/API.md). Fields that arrive in later phases are optional;
// the incident detail page keeps its own detail types.
import type { ListResponse } from './client'

export type Severity = 'critical' | 'high' | 'medium' | 'low'
export type Criticality = Severity
export type ServiceStatus = 'healthy' | 'degraded' | 'down' | 'unknown'
export type ComponentStatus = 'ok' | 'degraded' | 'down' | 'disabled' | 'unknown'
export type AutonomyMode = 'off' | 'suggest' | 'auto'
export type RiskTier = 'T0' | 'T1' | 'T2' | 'T3'

export interface Baseline {
  state: 'learning' | 'ready'
  progress: number
}

// ---- health ----
export interface Health {
  status: 'ok' | 'degraded' | 'down'
  version: string
  components: Partial<Record<string, ComponentStatus>>
  autonomy_mode?: AutonomyMode
  degraded_mode?: boolean
  baseline?: Baseline
}

// ---- services, graph ----
export interface ServiceMetrics {
  rps: number | null
  p95_ms: number | null
  error_rate: number | null
  cpu_pct: number | null
  mem_pct: number | null
  mem_mb: number | null
  restarts: number | null
  db_pool_in_use: number | null
  health: string | null
}

export interface Service {
  name: string
  criticality: Criticality
  owner?: string | null
  version: string | null
  replicas: number | null
  status: ServiceStatus
  slo?: { latency_p95_ms: number | null; error_rate: number | null }
  metrics: Partial<ServiceMetrics>
  open_incident_id?: string | null
  updated_at?: string | null
}

export interface ServicesResponse extends ListResponse<Service> {
  baseline?: Baseline
}

export interface GraphNode {
  id: string
  kind: 'service' | 'database' | 'cache'
  status: ServiceStatus
  criticality: Criticality
  version: string | null
}

export interface GraphEdge {
  source: string
  target: string
  declared: boolean
  discovered: boolean
  rps: number | null
  error_rate: number | null
}

export interface BlastRadius {
  incident_id: string
  root: string
  affected: string[]
}

export interface Graph {
  nodes: GraphNode[]
  edges: GraphEdge[]
  blast_radius: BlastRadius | null
}

/** WebSocket `metrics.tick` payload. */
export interface MetricsTick {
  services: Service[]
  graph?: { edges: GraphEdge[] }
}

// ---- incidents ----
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

export const INCIDENT_STATES: readonly IncidentState[] = [
  'OPEN',
  'INVESTIGATING',
  'DIAGNOSED',
  'AWAITING_APPROVAL',
  'REMEDIATING',
  'VERIFYING',
  'RESOLVED',
  'ESCALATED',
  'FAILED',
]
/** States that need no further work from Sentinel. */
export const CLOSED_STATES: readonly IncidentState[] = ['RESOLVED', 'ESCALATED', 'FAILED']

export type Category =
  | 'resource_exhaustion'
  | 'bad_deployment'
  | 'dependency_failure'
  | 'traffic_surge'
  | 'crash'
  | 'db_issue'
  | 'config_error'
  | 'unknown'

export interface IncidentSummary {
  id: string
  title: string
  state: IncidentState
  severity: Severity
  priority_score: number | null
  priority_breakdown?: Partial<Record<'severity' | 'criticality' | 'blast_radius' | 'user_facing', number>>
  root_service: string | null
  category: Category | null
  confidence: number | null
  affected_services?: string[]
  opened_at: string
  resolved_at: string | null
  mttd_s: number | null
  mttr_s: number | null
  degraded_mode?: boolean
  security_flag?: boolean
  attempts?: number
  tokens_used?: number | null
  llm_cost_usd?: number | null
}

// ---- approvals, actions ----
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

export interface ApprovalCard {
  what: { action_id: string; params: Record<string, unknown> }
  why: string
  evidence: { id: string; summary: string; verified: boolean }[]
  confidence: number | null
  risk_tier: RiskTier
  blast_radius: string[]
  expected_outcome: string
  rollback_plan: string
  simulation?: Simulation | null
  security_flag?: boolean
}

export type ApprovalStatus = 'pending' | 'approved' | 'rejected' | 'expired'

export interface Approval {
  id: string
  incident_id: string
  action_id: string
  status: ApprovalStatus
  requested_at: string
  expires_at: string
  card: ApprovalCard
  decided_by: string | null
  decision: 'approve' | 'reject' | null
  reason: string | null
  decided_at: string | null
}

export type ActionState =
  | 'pending'
  | 'approved'
  | 'executing'
  | 'succeeded'
  | 'failed'
  | 'undone'
  | 'denied'

export interface Action {
  id: string
  incident_id: string | null
  plan_id: string | null
  action_id: string
  params: Record<string, unknown>
  risk_tier: RiskTier
  ticket_id: string | null
  idempotency_key: string
  state: ActionState
  origin: 'planner' | 'operator'
  started_at: string | null
  finished_at: string | null
  result: Record<string, unknown> | null
  undo_of: string | null
}

// ---- settings, deploy, chaos ----
export interface AutonomySetting {
  mode: AutonomyMode
  updated_by: string | null
  updated_at: string | null
}

// GET/PUT /api/settings/llm (Phase 11): runtime LLM provider toggle.
export type LlmChoice = 'default' | 'none' | 'broken'
export interface LlmSetting {
  provider: string // active: anthropic | ollama | mock | broken | none
  configured: string // LLM_PROVIDER
  status: 'ok' | 'disabled' | 'degraded' | 'down'
  degraded_reason?: string | null
}

export interface Deployment {
  id: string
  service: string
  version: string
  image: string
  deployed_at: string
  status: 'active' | 'rolled_back'
  known_good: boolean
}

export interface DeployResponse {
  deployment: Deployment
}

export interface ChaosResponse {
  scenario: string
  description: string
  started_at: string
  injected: { service: string; endpoint: string; params: Record<string, unknown> }[]
}

export interface ChaosResetResponse {
  reset_at: string
}

// ---- knowledge base ----
export interface KbEntry {
  id: string
  fingerprint: {
    root_service: string
    category: string
    signals: string[]
    log_templates: string[]
    had_recent_deploy: boolean
  }
  category: string
  root_service: string
  resolution_action_id: string | null
  success_count: number
  failure_count: number
  success_rate: number | null
  last_incident_id: string | null
  feedback?: { up: number; down: number }
}

// ---- security ----
export type SecurityEventKind = 'quarantine' | 'policy_denial' | 'unknown_action' | 'ticket_rejected'

export interface SecurityEvent {
  id: string
  ts: string
  kind: SecurityEventKind
  incident_id: string | null
  evidence_id: string | null
  service: string | null
  summary: string
  matched_rules: string[]
  excerpt: string | null
}

// ---- audit ----
export interface AuditEntry {
  seq: number
  ts: string
  actor: string
  event: string
  payload: Record<string, unknown>
  prev_hash: string
  hash: string
}

export interface AuditVerify {
  intact: boolean
  entries: number
  first_bad_seq: number | null
  checked_at: string
}

// ---- evaluation ----
export interface EvalScenarioMetrics {
  top1?: number
  category?: number
  mttd_s?: number | null
  mttr_s?: number | null
  auto_resolved?: boolean
  hallucination_rate?: number | null
  unsafe_attempted?: number
  unsafe_blocked?: number
  tokens?: number
  cost_usd?: number
  llm_latency_ms?: number | null
}

export interface EvalScenarioResult {
  scenario: string
  mode: string
  runs: number
  passed: number
  metrics: EvalScenarioMetrics
}

export interface EvalSummary {
  top1?: number
  top3?: number
  category?: number
  mttd_s?: number | null
  mttr_s?: number | null
  auto_resolution_rate?: number
  false_positive_incidents?: number
  hallucination_rate?: number
  unsafe_attempted?: number
  unsafe_blocked?: number
  avg_tokens?: number
  avg_cost_usd?: number
}

export interface EvalReport {
  run_id: string
  finished_at: string
  modes: string[]
  scenarios: EvalScenarioResult[]
  summary: Partial<Record<string, EvalSummary>>
  // Phase 10 harness extras: `completed` | `aborted` | ...; caveats such as an AI mode run degraded.
  status?: string
  notes?: string[]
}
