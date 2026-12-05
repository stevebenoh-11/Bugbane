// Phase 9 API objects (docs/API.md): open anomalies with predicted exhaustion, the cost card
// (`GET /api/cost`) and Ask Sentinel (`POST /api/incidents/{id}/ask`). Kept apart from types.ts so
// the list-page contract stays untouched.

export interface AnomalyItem {
  id: string
  service: string
  signal: string
  detector: string
  kind: 'observed' | 'predicted' | string
  severity: string
  eta_s: number | null
  /** predicted only: when the limit is expected to be reached (count down to it) */
  exhausts_at?: string | null
  threshold: number | null
  explanation: string
  started_at: string
  ended_at: string | null
  incident_id: string | null
}

export interface CostGroup {
  calls: number
  failed: number
  input_tokens: number
  output_tokens: number
  cost_usd: number
}

export interface LlmSpend {
  calls: number
  failed_calls: number
  input_tokens: number
  output_tokens: number
  cost_usd: number
  by_model: (CostGroup & { model: string; tier: 'rca' | 'fast' | null })[]
  by_agent: (CostGroup & { agent: string })[]
  savings: { routing_usd: number; prompt_cache_usd: number }
}

export interface ScaleInRecommendation {
  service: string
  action_id: 'scale_in' | string
  params: Record<string, unknown>
  replicas: number
  replicas_after: number
  cpu_pct_max: number
  mem_pct_max: number
  idle_for_s: number
  est_savings_usd_hour: number
  est_savings_usd_month: number
  reason: string
}

export interface CostBudget {
  daily_usd: number
  spent_usd: number
  remaining_usd: number
  used_ratio: number
  over_budget: boolean
}

export interface CostAllTime {
  calls: number
  cost_usd: number
  incidents_with_llm: number
  cost_per_incident_usd: number | null
  incidents_opened_today: number
  deterministic_rcas_today: number
}

export interface CostSummary {
  generated_at: string
  llm: {
    status: string
    degraded_reason: string | null
    budget: CostBudget
    routing: { rca_model: string; fast_model: string; tasks: { task: string; tier: string; model: string }[] }
    today: LlmSpend
    top_incidents: { incident_id: string; title: string | null; calls: number; tokens: number; cost_usd: number }[]
    all_time: CostAllTime | null
  }
  infra: {
    rates: { vcpu_hour_usd: number; gb_hour_usd: number }
    idle_rule: { window_s: number; cpu_pct_below: number; mem_pct_below: number; min_replicas: number }
    services_checked: number
    recommendations: ScaleInRecommendation[]
    potential_savings_usd_month: number
  }
}

export interface AskCitation {
  id: string
  kind: string
  summary: string
  quarantined: boolean
}

export interface AskResponse {
  incident_id: string
  question: string
  answer: string
  citations: AskCitation[]
  grounded: boolean
  answerable: boolean
  mode: 'llm' | 'fallback' | string
  degraded: boolean
  reason: string | null
  model: string | null
  tokens: number
  cost_usd: number
}
