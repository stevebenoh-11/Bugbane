// Overview KPIs derived client-side from /api/incidents, /api/services and /api/approvals.
// The brain has no KPI endpoint, so the tiles label which numbers are approximations.
import { CLOSED_STATES, type Approval, type IncidentSummary, type Service } from '../api/types'
import { mean } from './format'

export interface Kpis {
  servicesHealthy: number
  servicesTotal: number
  unhealthy: string[]
  openIncidents: number
  escalated: number
  mttdS: number | null
  mttdN: number
  mttrS: number | null
  mttrN: number
  autoResolvedRate: number | null
  closedN: number
  costToday: number
  tokensToday: number
}

function utcDay(ts: string): string {
  return ts.slice(0, 10)
}

export function computeKpis(
  incidents: readonly IncidentSummary[],
  services: readonly Service[],
  approvals: readonly Approval[],
  now: Date = new Date(),
): Kpis {
  const closed = incidents.filter((i) => CLOSED_STATES.includes(i.state))
  const approvedIncidents = new Set(
    approvals.filter((a) => a.status === 'approved').map((a) => a.incident_id),
  )
  // Auto-resolved ≈ RESOLVED without any approved human approval, over all closed incidents.
  const autoResolved = closed.filter((i) => i.state === 'RESOLVED' && !approvedIncidents.has(i.id))
  const mttd = incidents.map((i) => i.mttd_s).filter((v) => v !== null && v !== undefined)
  const mttr = incidents.map((i) => i.mttr_s).filter((v) => v !== null && v !== undefined)
  const today = now.toISOString().slice(0, 10)
  const todays = incidents.filter((i) => utcDay(i.opened_at) === today)
  return {
    servicesHealthy: services.filter((s) => s.status === 'healthy').length,
    servicesTotal: services.length,
    unhealthy: services.filter((s) => s.status !== 'healthy').map((s) => `${s.name} (${s.status})`),
    openIncidents: incidents.filter((i) => !CLOSED_STATES.includes(i.state)).length,
    escalated: incidents.filter((i) => i.state === 'ESCALATED').length,
    mttdS: mean(mttd),
    mttdN: mttd.length,
    mttrS: mean(mttr),
    mttrN: mttr.length,
    autoResolvedRate: closed.length > 0 ? autoResolved.length / closed.length : null,
    closedN: closed.length,
    costToday: todays.reduce((sum, i) => sum + (i.llm_cost_usd ?? 0), 0),
    tokensToday: todays.reduce((sum, i) => sum + (i.tokens_used ?? 0), 0),
  }
}
