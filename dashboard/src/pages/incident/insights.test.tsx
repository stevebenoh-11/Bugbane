import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { AskResponse } from '../../api/insights'
import { apiError, json, mockFetch } from '../../test/fetchMock'
import { AskSentinel } from './AskSentinel'
import { PredictionPanel } from './Prediction'
import type { Prediction } from './types'

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

const prediction: Prediction = {
  anomaly_id: 'AN-0001',
  service: 'orders',
  signal: 'mem_mb',
  resource: 'memory',
  status: 'active',
  eta_s: 220,
  exhausts_at: '2026-12-05T10:23:40Z',
  remaining_s: 220,
  limit: 256,
  predicted_at: '2026-12-05T10:20:00Z',
  explanation: 'memory trend reaches the 256 MB limit',
  preempted_by: null,
  preempted_action: null,
  preempted_at: null,
  margin_s: null,
}

function answer(over: Partial<AskResponse> = {}): AskResponse {
  return {
    incident_id: 'INC-0004',
    question: 'Why did this happen?',
    answer: 'orders leaked memory (EV-0002); restart freed it (EV-0005).',
    citations: [
      { id: 'EV-0002', kind: 'metric', summary: 'orders memory rising', quarantined: false },
      { id: 'EV-0005', kind: 'event', summary: 'orders restarted', quarantined: false },
    ],
    grounded: true,
    answerable: true,
    mode: 'llm',
    degraded: false,
    reason: null,
    model: 'model-fast',
    tokens: 1200,
    cost_usd: 0.0021,
    ...over,
  }
}

describe('PredictionPanel', () => {
  it('counts down while the prediction is active', () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2026-12-05T10:20:00Z'))
    render(<PredictionPanel prediction={prediction} />)
    const panel = screen.getByTestId('prediction-panel')
    expect(panel.getAttribute('data-status')).toBe('active')
    expect(panel.textContent).toContain('Predicted memory exhaustion in 3m 40s')
    expect(panel.textContent).toContain('AN-0001')
    expect(panel.textContent).toContain('limit 256 MB')
  })

  it('reports a pre-emptive action that averted the exhaustion', () => {
    render(
      <PredictionPanel
        prediction={{
          ...prediction,
          status: 'averted',
          preempted_action: 'restart_service',
          preempted_by: 'ACT-0003',
          margin_s: 150,
        }}
      />,
    )
    const panel = screen.getByTestId('prediction-panel')
    expect(panel.getAttribute('data-status')).toBe('averted')
    expect(panel.textContent).toContain('orders memory exhaustion averted')
    expect(panel.textContent).toContain('Pre-emptive restart_service (ACT-0003) ran 2m 30s before the predicted limit.')
  })
})

describe('AskSentinel', () => {
  it('posts the question and renders the answer with evidence links', async () => {
    const user = userEvent.setup()
    const bodies: unknown[] = []
    const fetch = mockFetch({
      '/api/incidents/INC-0004/ask': (_url: string, init?: RequestInit) => {
        bodies.push(JSON.parse(String(init?.body)))
        return json(answer())
      },
    })
    render(<AskSentinel incidentId="INC-0004" />)
    await user.type(screen.getByLabelText('Question about this incident'), '  Why did this happen?  ')
    await user.click(screen.getByRole('button', { name: 'Ask' }))

    const answers = await screen.findByRole('list', { name: 'Answers' })
    await waitFor(() => expect(answers.textContent).toContain('orders leaked memory'))
    expect(fetch.mock.calls[0]?.[1]?.method).toBe('POST')
    expect(bodies).toEqual([{ question: 'Why did this happen?' }])
    const links = within(answers).getAllByRole('link', { name: /^EV-0002/ })
    expect(links.map((a) => a.getAttribute('href'))).toEqual(['#ev-EV-0002', '#ev-EV-0002'])
    expect(answers.textContent).toContain('model-fast · $0.0021')
    expect(answers.textContent).not.toContain('deterministic answer')
  })

  it('flags a deterministic (degraded) answer', async () => {
    const user = userEvent.setup()
    mockFetch({
      '/api/incidents/INC-0004/ask': answer({
        mode: 'fallback',
        degraded: true,
        reason: 'budget_exceeded',
        model: null,
        tokens: 0,
        cost_usd: 0,
      }),
    })
    render(<AskSentinel incidentId="INC-0004" />)
    await user.click(screen.getByRole('button', { name: 'What evidence supports the root cause?' }))
    const answers = await screen.findByRole('list', { name: 'Answers' })
    await waitFor(() => expect(answers.textContent).toContain('deterministic answer (budget_exceeded)'))
  })

  it('shows the API error (rate limit) in place of the answer', async () => {
    const user = userEvent.setup()
    mockFetch({ '/api/incidents/INC-0004/ask': () => apiError(429, 'rate_limited', 'too many questions') })
    render(<AskSentinel incidentId="INC-0004" />)
    await user.click(screen.getByRole('button', { name: 'Why did this happen?' }))
    expect((await screen.findByRole('alert')).textContent).toContain('too many questions')
  })

  it('keeps the Ask button disabled for a too-short question', async () => {
    const user = userEvent.setup()
    const fetch = mockFetch({})
    render(<AskSentinel incidentId="INC-0004" />)
    await user.type(screen.getByLabelText('Question about this incident'), 'hi')
    expect((screen.getByRole('button', { name: 'Ask' }) as HTMLButtonElement).disabled).toBe(true)
    expect(fetch).not.toHaveBeenCalled()
  })
})
