// Evaluation page against a mocked brain: the latest run, its per-scenario rows and its caveats.
import { render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'
import App from '../App'
import { liveHub } from '../live/live'
import { mockFetch } from '../test/fetchMock'

const HEALTH = {
  status: 'ok',
  version: '0.1.0',
  components: { brain: 'ok', db: 'ok', executor: 'ok', prometheus: 'ok', collectors: 'ok', llm: 'ok' },
  autonomy_mode: 'auto',
  degraded_mode: false,
  baseline: { state: 'ready', progress: 1 },
}

const REPORT = {
  run_id: 'EVAL-20261205-140000',
  finished_at: '2026-12-05T14:00:00Z',
  status: 'aborted',
  modes: ['ai', 'rules_only'],
  notes: ["ai: LLM status 'disabled': 'ai' runs used the deterministic fallback"],
  scenarios: [
    {
      scenario: 'S1',
      mode: 'ai',
      runs: 1,
      passed: 1,
      metrics: { top1: 1, category: 1, mttd_s: 41, mttr_s: 118, auto_resolved: true, tokens: 0, cost_usd: 0 },
    },
    { scenario: 'S9', mode: 'rules_only', runs: 1, passed: 0, metrics: { false_positive_incidents: 1 } },
  ],
  summary: {
    ai: { top1: 1, top3: 1, category: 1, mttd_s: 41, mttr_s: 118, auto_resolution_rate: 1 },
    rules_only: { false_positive_incidents: 1 },
  },
}

function at(path: string) {
  window.history.pushState({}, '', path)
  return render(<App />)
}

afterEach(() => {
  liveHub.stop()
})

describe('EvalPage', () => {
  it('shows the latest run, scenario rows with missing metrics as dashes, and the caveats', async () => {
    mockFetch({
      '/api/health': HEALTH,
      '/api/settings/autonomy': { mode: 'auto', updated_by: 'admin', updated_at: null },
      '/api/approvals': { items: [], total: 0 },
      '/api/eval/latest': REPORT,
    })
    at('/eval')
    expect(await screen.findByText(/Latest run EVAL-20261205-140000/)).toBeTruthy()
    const notes = await screen.findByTestId('eval-notes')
    expect(notes.textContent).toContain('Run aborted')
    expect(notes.textContent).toContain('deterministic fallback')
    expect(screen.getByText('S9')).toBeTruthy()
    expect(screen.getByText('0/1')).toBeTruthy()
  })

  it('shows how to start a run when the brain answers null (no run yet)', async () => {
    mockFetch({
      '/api/health': HEALTH,
      '/api/settings/autonomy': { mode: 'auto', updated_by: 'admin', updated_at: null },
      '/api/approvals': { items: [], total: 0 },
      '/api/eval/latest': null,
    })
    at('/eval')
    expect(await screen.findByText(/No evaluation run yet/)).toBeTruthy()
  })
})
