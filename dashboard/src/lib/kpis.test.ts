import { describe, expect, it } from 'vitest'
import type { Service } from '../api/types'
import { approval, incident } from '../test/fixtures'
import { computeKpis } from './kpis'

const svc = (name: string, status: Service['status']): Service => ({
  name,
  criticality: 'high',
  version: 'v1',
  replicas: 1,
  status,
  metrics: {},
})

describe('computeKpis', () => {
  it('derives health, open count, means, auto-resolution and cost of the UTC day', () => {
    const k = computeKpis(
      [
        incident({ id: 'INC-1', state: 'RESOLVED', mttd_s: 40, mttr_s: 100, llm_cost_usd: 0.05, tokens_used: 1000 }),
        incident({ id: 'INC-2', state: 'RESOLVED', mttd_s: 20, mttr_s: 200, opened_at: '2026-12-04T23:59:00Z' }),
        incident({ id: 'INC-3', state: 'ESCALATED', mttd_s: null, llm_cost_usd: 0.02, tokens_used: 500 }),
        incident({ id: 'INC-4', state: 'INVESTIGATING', mttd_s: 30, llm_cost_usd: null, tokens_used: null }),
      ],
      [svc('gateway', 'healthy'), svc('orders', 'down')],
      [approval({ incident_id: 'INC-2', status: 'approved' }), approval({ incident_id: 'INC-1', status: 'rejected' })],
      new Date('2026-12-05T12:00:00Z'),
    )
    expect(k.servicesHealthy).toBe(1)
    expect(k.unhealthy).toEqual(['orders (down)'])
    expect(k.openIncidents).toBe(1)
    expect(k.escalated).toBe(1)
    expect(k.mttdS).toBe(30)
    expect(k.mttrS).toBe(150)
    // closed: INC-1 (auto), INC-2 (human-approved), INC-3 (escalated) → 1/3
    expect(k.autoResolvedRate).toBeCloseTo(1 / 3)
    expect(k.costToday).toBeCloseTo(0.07)
    expect(k.tokensToday).toBe(1500)
  })

  it('has no auto-resolution rate before anything closed', () => {
    expect(computeKpis([incident({ state: 'OPEN' })], [], []).autoResolvedRate).toBeNull()
  })
})
