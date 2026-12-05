import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router'
import { describe, expect, it, vi } from 'vitest'
import type { AnomalyItem, CostSummary } from '../api/insights'
import { incident } from '../test/fixtures'
import { CostOptimizationView } from './CostOptimizationCard'
import { PredictionBannerView } from './PredictionBanner'
import { PriorityScore } from './PriorityScore'

const NOW = Date.parse('2026-12-05T10:20:00Z')

function cost(over: Partial<CostSummary['infra']> = {}): CostSummary {
  const spend = {
    calls: 4,
    failed_calls: 1,
    input_tokens: 12_000,
    output_tokens: 3_000,
    cost_usd: 0.39,
    by_model: [],
    by_agent: [],
    savings: { routing_usd: 0.02, prompt_cache_usd: 1.71 },
  }
  return {
    generated_at: '2026-12-05T10:20:00Z',
    llm: {
      status: 'ok',
      degraded_reason: null,
      budget: { daily_usd: 5, spent_usd: 0.39, remaining_usd: 4.61, used_ratio: 0.078, over_budget: false },
      routing: {
        rca_model: 'model-rca',
        fast_model: 'model-fast',
        tasks: [
          { task: 'investigator', tier: 'rca', model: 'model-rca' },
          { task: 'ask', tier: 'fast', model: 'model-fast' },
        ],
      },
      today: spend,
      top_incidents: [{ incident_id: 'INC-0007', title: 'orders', calls: 3, tokens: 9000, cost_usd: 0.3 }],
      all_time: {
        calls: 10,
        cost_usd: 1.2,
        incidents_with_llm: 4,
        cost_per_incident_usd: 0.3,
        incidents_opened_today: 5,
        deterministic_rcas_today: 1,
      },
    },
    infra: {
      rates: { vcpu_hour_usd: 0.04048, gb_hour_usd: 0.004445 },
      idle_rule: { window_s: 600, cpu_pct_below: 5, mem_pct_below: 30, min_replicas: 1 },
      services_checked: 6,
      recommendations: [],
      potential_savings_usd_month: 0,
      ...over,
    },
  }
}

describe('PriorityScore', () => {
  it('shows the rounded score and explains it in a tooltip without bubbling the click', async () => {
    const user = userEvent.setup()
    const onRow = vi.fn()
    render(
      <div onClick={onRow}>
        <PriorityScore score={82.06} breakdown={{ severity: 35, criticality: 18.75, blast_radius: 8.3, user_facing: 20 }} />
      </div>,
    )
    const button = screen.getByRole('button', { name: /^Priority 82 = severity 35\.0\/35/ })
    expect(button.textContent).toContain('82')
    const tip = screen.getByRole('tooltip', { hidden: true })
    expect(tip.textContent).toContain('Priority 82.1 / 100')
    expect(tip.textContent).toContain('Blast radius')
    expect(tip.textContent).toContain('8.3/20')
    expect(tip.textContent).toContain('sorted by it')
    await user.click(button)
    expect(onRow).not.toHaveBeenCalled()
  })

  it('renders a dash when there is no score yet', () => {
    render(<PriorityScore score={null} />)
    expect(screen.getByRole('button', { name: /^No priority yet/ }).textContent).toContain('—')
  })
})

describe('PredictionBannerView', () => {
  const leak: AnomalyItem = {
    id: 'AN-0002',
    service: 'orders',
    signal: 'mem_mb',
    detector: 'predictive',
    kind: 'predicted',
    severity: 'warning',
    eta_s: 220,
    exhausts_at: '2026-12-05T10:23:40Z',
    threshold: 256,
    explanation: 'memory trend reaches the limit',
    started_at: '2026-12-05T10:19:00Z',
    ended_at: null,
    incident_id: 'INC-0004',
  }

  it('renders nothing without an open prediction', () => {
    const { container } = render(<PredictionBannerView anomalies={[]} incidents={[]} now={NOW} />)
    expect(container.innerHTML).toBe('')
  })

  it('counts down to the predicted exhaustion and links the incident', () => {
    render(
      <MemoryRouter>
        <PredictionBannerView anomalies={[leak]} incidents={[incident({ state: 'INVESTIGATING' })]} now={NOW} />
      </MemoryRouter>,
    )
    const banner = screen.getByTestId('prediction-banner')
    expect(banner.textContent).toContain('Predicted memory exhaustion in 3m 40s')
    expect(within(banner).getByRole('link', { name: 'INC-0004' }).getAttribute('href')).toBe('/incidents/INC-0004')
  })

  it('says the pre-emptive fix is running once the incident remediates', () => {
    render(
      <MemoryRouter>
        <PredictionBannerView anomalies={[leak]} incidents={[incident({ state: 'REMEDIATING' })]} now={NOW} />
      </MemoryRouter>,
    )
    expect(screen.getByTestId('prediction-banner').textContent).toContain('pre-emptive fix running')
  })
})

describe('CostOptimizationView', () => {
  it('shows spend against the budget, routing savings and the model per task', () => {
    render(
      <MemoryRouter>
        <CostOptimizationView data={cost()} />
      </MemoryRouter>,
    )
    const card = screen.getByTestId('cost-card')
    expect(card.textContent).toContain('$0.39')
    expect(card.textContent).toContain('4 LLM calls · 15k tokens · 1 failed')
    expect(card.textContent).toContain('$0.39 of $5.00 daily budget · $4.61 left')
    expect(card.textContent).toContain('$1.73') // 0.02 routing + 1.71 prompt cache
    expect(card.textContent).toContain('model-fast')
    expect(screen.getByRole('meter', { name: 'Daily LLM budget used' }).getAttribute('aria-valuenow')).toBe('0.078')
    expect(within(card).getByRole('link', { name: 'INC-0007' })).toBeTruthy()
    expect(card.textContent).toContain('No idle replicas among 6 services')
  })

  it('lists scale-in recommendations with the monthly saving', () => {
    render(
      <MemoryRouter>
        <CostOptimizationView
          data={cost({
            potential_savings_usd_month: 8.2,
            recommendations: [
              {
                service: 'catalog',
                action_id: 'scale_in',
                params: { replicas: 1 },
                replicas: 2,
                replicas_after: 1,
                cpu_pct_max: 1.2,
                mem_pct_max: 12,
                idle_for_s: 900,
                est_savings_usd_hour: 0.0112,
                est_savings_usd_month: 8.2,
                reason: 'idle for 15m',
              },
            ],
          })}
        />
      </MemoryRouter>,
    )
    const card = screen.getByTestId('cost-card')
    expect(card.textContent).toContain('catalog 2→1')
    expect(card.textContent).toContain('$8.20/mo')
    expect(card.textContent).toContain('Recommendation only')
  })
})
