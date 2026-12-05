// Page smoke tests: the whole app (router, auth gate, layout, lazy pages) against a mocked brain.
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it } from 'vitest'
import App from './App'
import { liveHub } from './live/live'
import { apiError, calls, json, mockFetch } from './test/fetchMock'
import { approval, incident } from './test/fixtures'

const HEALTH = {
  status: 'ok',
  version: '0.1.0',
  components: { brain: 'ok', db: 'ok', executor: 'ok', prometheus: 'ok', collectors: 'ok', llm: 'disabled' },
  autonomy_mode: 'auto',
  degraded_mode: true,
  baseline: { state: 'ready', progress: 1 },
}

const SERVICE = {
  criticality: 'high',
  version: 'v1',
  replicas: 1,
  status: 'healthy',
  metrics: { rps: 12.4, p95_ms: 84, error_rate: 0.002, cpu_pct: 7.5, mem_pct: 31.2, mem_mb: 80.1 },
  open_incident_id: null,
}

function brain(extra: Record<string, unknown> = {}) {
  return mockFetch({
    '/api/health': HEALTH,
    '/api/settings/autonomy': { mode: 'auto', updated_by: 'admin', updated_at: null },
    '/api/approvals': { items: [approval()], total: 1 },
    '/api/incidents': {
      items: [
        incident(),
        incident({ id: 'INC-0003', title: 'payments bad deploy', state: 'RESOLVED', priority_score: 60, mttr_s: 185 }),
      ],
      total: 2,
    },
    '/api/services': {
      items: [
        { ...SERVICE, name: 'gateway' },
        { ...SERVICE, name: 'orders', status: 'degraded', open_incident_id: 'INC-0004' },
      ],
      total: 2,
    },
    '/api/graph': {
      nodes: [
        { id: 'gateway', kind: 'service', status: 'healthy', criticality: 'critical', version: 'v1' },
        { id: 'orders', kind: 'service', status: 'degraded', criticality: 'high', version: 'v1' },
      ],
      edges: [{ source: 'gateway', target: 'orders', declared: true, discovered: true, rps: 15.2, error_rate: 0 }],
      blast_radius: { incident_id: 'INC-0004', root: 'orders', affected: ['gateway'] },
    },
    ...extra,
  })
}

function at(path: string) {
  window.history.pushState({}, '', path)
  return render(<App />)
}

afterEach(() => {
  liveHub.stop()
})

describe('App smoke', () => {
  it('incidents list: priority-sorted request, rows link to the detail page, degraded banner', async () => {
    const fetch = brain()
    at('/incidents')
    const link = await screen.findByRole('link', { name: 'INC-0004' })
    expect(link.getAttribute('href')).toBe('/incidents/INC-0004')
    expect(screen.getByText('orders memory exhaustion predicted')).toBeTruthy()
    expect(screen.getByText('payments bad deploy')).toBeTruthy()
    expect(calls(fetch)).toContain('/api/incidents?sort=priority&limit=200')
    expect(await screen.findByTestId('degraded-banner')).toBeTruthy()
    // pending approvals badge in the sidebar
    const nav = screen.getByRole('navigation', { name: 'Main' })
    expect(within(nav).getByLabelText('1 pending')).toBeTruthy()
  })

  it('incidents list: the state filter is sent to the API', async () => {
    const user = userEvent.setup()
    const fetch = brain()
    at('/incidents')
    await screen.findByRole('link', { name: 'INC-0004' })
    await user.click(screen.getByRole('button', { name: 'resolved' }))
    await waitFor(() => expect(calls(fetch)).toContain('/api/incidents?sort=priority&limit=200&state=RESOLVED'))
  })

  it('overview: KPI tiles and recent incidents render from the API', async () => {
    brain()
    at('/')
    expect(await screen.findByText('Services healthy')).toBeTruthy()
    await waitFor(() => expect(screen.getByText('1/2')).toBeTruthy())
    expect(screen.getByText('Open incidents')).toBeTruthy()
    expect(screen.getByText('42s')).toBeTruthy() // MTTD of the one incident with mttd_s
    expect(screen.getByText('3m 05s')).toBeTruthy() // MTTR
    expect(await screen.findByTestId('service-map')).toBeTruthy()
  })

  it('approvals inbox shows the pending card', async () => {
    brain()
    at('/approvals')
    expect(await screen.findByText(/deployed 3 min before/)).toBeTruthy()
    expect(await screen.findByRole('button', { name: 'Approve' })).toBeTruthy()
  })

  it('chaos lab explains chaos_disabled instead of failing', async () => {
    const user = userEvent.setup()
    brain({ '/api/chaos/': () => apiError(403, 'chaos_disabled', 'chaos disabled') })
    at('/chaos')
    await user.click(await screen.findByRole('button', { name: /Run S1/ }))
    expect(await screen.findByText(/Chaos is disabled/)).toBeTruthy()
  })

  it('evaluation and security pages show empty states on 404/501', async () => {
    brain({
      '/api/eval/latest': () => apiError(404, 'not_found'),
      '/api/security/events': () => apiError(501, 'not_implemented'),
    })
    const view = at('/eval')
    expect(await screen.findByText(/No evaluation run yet/)).toBeTruthy()
    view.unmount()
    at('/security')
    expect(await screen.findByText(/security events API is not available/)).toBeTruthy()
  })

  it('auth gate: 401 probe shows the login page; a bad password is explained; success enters the app', async () => {
    const user = userEvent.setup()
    let authed = false
    mockFetch({
      '/api/health': HEALTH,
      '/api/auth/login': (_u: string, init?: RequestInit) => {
        const body = JSON.parse(String(init?.body)) as { password: string }
        if (body.password !== 'right-password') return apiError(401, 'unauthenticated')
        authed = true
        return json({
          access_token: 'tkn',
          token_type: 'bearer',
          expires_in: 3600,
          user: { username: 'admin', role: 'admin' },
        })
      },
      '/api/settings/autonomy': () =>
        authed ? json({ mode: 'auto', updated_by: null, updated_at: null }) : apiError(401, 'unauthenticated'),
      '/api/': () => (authed ? json({ items: [], total: 0 }) : apiError(401, 'unauthenticated')),
    })
    at('/kb')
    await user.type(await screen.findByLabelText('Username'), 'admin')
    await user.type(screen.getByLabelText('Password'), 'wrong')
    await user.click(screen.getByRole('button', { name: 'Sign in' }))
    expect(await screen.findByText('Wrong username or password.')).toBeTruthy()

    await user.clear(screen.getByLabelText('Password'))
    await user.type(screen.getByLabelText('Password'), 'right-password')
    await user.click(screen.getByRole('button', { name: 'Sign in' }))
    expect(await screen.findByRole('heading', { name: 'Knowledge base' })).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Log out' })).toBeTruthy()
  })
})
