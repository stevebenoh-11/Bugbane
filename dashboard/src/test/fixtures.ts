import type { Approval, IncidentSummary } from '../api/types'

export function incident(over: Partial<IncidentSummary> = {}): IncidentSummary {
  return {
    id: 'INC-0004',
    title: 'orders memory exhaustion predicted',
    state: 'VERIFYING',
    severity: 'critical',
    priority_score: 82,
    priority_breakdown: { severity: 35, criticality: 18.75, blast_radius: 8.3, user_facing: 20 },
    root_service: 'orders',
    category: 'resource_exhaustion',
    confidence: 0.86,
    affected_services: ['orders', 'gateway'],
    opened_at: '2026-12-05T10:15:31Z',
    resolved_at: null,
    mttd_s: 42,
    mttr_s: null,
    degraded_mode: false,
    security_flag: false,
    attempts: 1,
    tokens_used: 18234,
    llm_cost_usd: 0.071,
    ...over,
  }
}

export function approval(over: Partial<Approval> = {}): Approval {
  return {
    id: 'APR-0003',
    incident_id: 'INC-0005',
    action_id: 'ACT-0009',
    status: 'pending',
    requested_at: '2026-12-05T10:20:00Z',
    expires_at: new Date(Date.now() + 9 * 60_000).toISOString(),
    card: {
      what: { action_id: 'rollback_deployment', params: { service: 'payments', target_version: 'v1' } },
      why: 'payments v2 deployed 3 min before 30% 500s began (EV-0041, EV-0043)',
      evidence: [{ id: 'EV-0041', summary: 'Deploy payments v1 → v2 at 10:16:02', verified: true }],
      confidence: 0.81,
      risk_tier: 'T2',
      blast_radius: ['payments', 'orders', 'gateway'],
      expected_outcome: 'error rate back under 1%, p95 under 300 ms within 60 s',
      rollback_plan: 'redeploy payments v2',
      simulation: {
        changes: [{ target: 'sentinel-payments-1', field: 'image', before: 'shoplite:v2', after: 'shoplite:v1' }],
        warnings: [],
      },
      security_flag: false,
    },
    decided_by: null,
    decision: null,
    reason: null,
    decided_at: null,
    ...over,
  }
}
