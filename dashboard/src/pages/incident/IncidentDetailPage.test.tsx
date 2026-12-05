// @vitest-environment jsdom
// Page wiring: the detail query subscribes to the right events and filters them by this incident
// (and its action ids); the trace query filters agent.trace by incident_id.
import { cleanup, render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import type { LiveMessage, LiveQueryOptions } from '../../live/live'
import { makeIncident } from './fixtures'
import IncidentDetailPage from './IncidentDetailPage'

const calls: { path: string | null; opts: LiveQueryOptions }[] = []
const role = { operator: true }

vi.mock('../../live/live', () => ({
  useLiveQuery: (path: string | null, opts: LiveQueryOptions = {}) => {
    calls.push({ path, opts })
    const data = path?.endsWith('/trace?limit=500')
      ? { items: [{ seq: 1, ts: '2026-12-05T10:15:52Z', agent: 'investigator', step: 'tool_call:get_logs', ok: true }], total: 1 }
      : makeIncident()
    return { data, error: undefined, loading: false, reload: () => {} }
  },
  useLiveEvents: () => {},
}))

vi.mock('../../auth/auth', () => ({
  useAuth: () => ({ can: (r: string) => (r === 'viewer' ? true : role.operator) }),
}))

beforeAll(() => {
  // recharts' ResponsiveContainer needs ResizeObserver, which jsdom lacks
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  )
})

afterEach(() => {
  cleanup()
  calls.length = 0
  role.operator = true
})

const msg = (type: string, data: unknown): LiveMessage => ({ type, ts: '2026-12-05T10:20:00Z', data })

function renderPage(id = 'INC-0004') {
  return render(
    <MemoryRouter initialEntries={[`/incidents/${id}`]}>
      <Routes>
        <Route path="/incidents/:id" element={<IncidentDetailPage />} />
      </Routes>
    </MemoryRouter>,
  )
}

describe('IncidentDetailPage', () => {
  it('renders the money screen sections', () => {
    renderPage()
    expect(screen.getByTestId('incident-timeline')).toBeTruthy()
    expect(screen.getByText('orders memory exhaustion predicted')).toBeTruthy()
    expect(screen.getByTestId('kb-callout').textContent).toContain('Seen before: INC-0001')
    expect(screen.getByText(/SECURITY FLAG/)).toBeTruthy()
    expect(screen.getByText('tool_call:get_logs')).toBeTruthy()
    expect(screen.getByTestId('verification-VER-0004')).toBeTruthy()
    expect(screen.getByRole('button', { name: /download report/i })).toBeTruthy()
    // operator: approval form, undo and feedback controls are present
    expect(screen.getByLabelText(/reason \(required\)/i)).toBeTruthy()
    expect(screen.getByRole('button', { name: /undo/i })).toBeTruthy()
    expect(screen.getByRole('button', { name: /thumbs up/i })).toBeTruthy()
  })

  it('hides operator controls from viewers', () => {
    role.operator = false
    renderPage()
    expect(screen.queryByLabelText(/reason \(required\)/i)).toBeNull()
    expect(screen.queryByRole('button', { name: /undo/i })).toBeNull()
    expect(screen.queryByRole('button', { name: /thumbs up/i })).toBeNull()
    expect(screen.getByText(/awaiting an operator decision/i)).toBeTruthy()
  })

  it('refetches the detail only for live events about this incident', () => {
    renderPage()
    const detail = calls.find((c) => c.path === '/api/incidents/INC-0004')!
    expect(detail).toBeTruthy()
    expect([...(detail.opts.events ?? [])].sort()).toEqual(
      ['action.executed', 'approval.requested', 'incident.updated', 'verification.update'],
    )
    // use the filter from the latest render (it sees the loaded action ids)
    const latest = [...calls].reverse().find((c) => c.path === '/api/incidents/INC-0004')!
    const f = latest.opts.filter!
    expect(f(msg('incident.updated', { id: 'INC-0004' }))).toBe(true)
    expect(f(msg('incident.updated', { id: 'INC-0001' }))).toBe(false)
    expect(f(msg('action.executed', { incident_id: 'INC-0004' }))).toBe(true)
    expect(f(msg('approval.requested', { incident_id: 'INC-0002' }))).toBe(false)
    expect(f(msg('verification.update', { action_id: 'ACT-0007' }))).toBe(true)
    expect(f(msg('verification.update', { action_id: 'ACT-0100' }))).toBe(false)

    const trace = calls.find((c) => c.path === '/api/incidents/INC-0004/trace?limit=500')!
    expect(trace.opts.events).toEqual(['agent.trace'])
    expect(trace.opts.filter!(msg('agent.trace', { incident_id: 'INC-0004' }))).toBe(true)
    expect(trace.opts.filter!(msg('agent.trace', { incident_id: 'INC-0005' }))).toBe(false)
  })
})
