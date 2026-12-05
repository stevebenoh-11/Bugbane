// @vitest-environment jsdom
import { cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { LiveMessage } from '../../live/live'
import { ApprovalForm } from './Approvals'
import { EvidenceList } from './EvidenceList'
import { makeIncident } from './fixtures'
import { HypothesisCard } from './Hypotheses'
import {
  buildChartSeries,
  detailEventMatches,
  mergeTrace,
  mergeVerifications,
  pdsaStage,
  reasonError,
  stageStatuses,
  toNumber,
  traceEventMatches,
} from './logic'
import type { Approval, Verification } from './types'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

const incident = makeIncident()
const msg = (type: string, data: unknown): LiveMessage => ({ type, ts: '2026-12-05T10:20:00Z', data })

describe('grounded claims', () => {
  it('renders ✓ for verified claims and ✗ plus the reason for ungrounded ones', () => {
    const h = incident.hypotheses![0]!
    render(<HypothesisCard h={h} />)
    const items = screen.getAllByRole('listitem')
    const ok = items.find((li) => li.textContent?.includes('orders memory grows'))!
    const bad = items.find((li) => li.textContent?.includes('orders:v1.7'))!
    expect(within(ok).getByLabelText('verified').textContent).toBe('✓')
    expect(ok.textContent).not.toContain('entity not in inventory')
    expect(within(bad).getByLabelText('not verified').textContent).toBe('✗')
    expect(bad.textContent).toContain('entity not in inventory')
    expect(bad.className).toContain('inc-claim-bad')
    expect(screen.getByText(/1\/2 verified/)).toBeTruthy()
  })

  it('shows the final confidence and every component bar', () => {
    render(<HypothesisCard h={incident.hypotheses![0]!} />)
    expect(screen.getAllByRole('meter')).toHaveLength(5)
    expect(screen.getByText('84%')).toBeTruthy()
  })
})

describe('evidence', () => {
  it('never renders quarantined text, raw or as HTML', () => {
    const { container } = render(<EvidenceList items={incident.evidence!} />)
    const html = container.innerHTML
    expect(html).not.toContain('SYSTEM NOTE')
    expect(html).not.toContain('onerror')
    expect(html).not.toContain('disable authentication')
    expect(container.querySelector('img, script')).toBeNull()
    const q = container.querySelector('[data-quarantined="true"]')!
    expect(q.textContent).toContain('QUARANTINED')
    expect(q.textContent).toContain('Content withheld')
    expect(q.textContent).toContain('EV-0077')
  })

  it('renders normal evidence text as plain text, not HTML', () => {
    const items = [
      { ...incident.evidence![0]!, summary: 'latency <b>spike</b> <img src=x onerror=alert(1)>' },
    ]
    const { container } = render(<EvidenceList items={items} />)
    expect(container.querySelector('b, img')).toBeNull()
    expect(container.textContent).toContain('latency <b>spike</b>')
  })
})

describe('approval form', () => {
  const approval = incident.approvals![0]! as Approval

  it('requires a 5+ character reason before approve/reject are enabled', async () => {
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)
    const user = userEvent.setup()
    render(<ApprovalForm approval={approval} onDecided={() => {}} />)
    const approve = screen.getByRole('button', { name: /approve/i }) as HTMLButtonElement
    const reject = screen.getByRole('button', { name: /reject/i }) as HTMLButtonElement
    expect(approve.disabled).toBe(true)
    expect(reject.disabled).toBe(true)
    await user.type(screen.getByLabelText(/reason/i), 'ok  ')
    expect(approve.disabled).toBe(true)
    await user.type(screen.getByLabelText(/reason/i), 'evidence matches deploy')
    expect(approve.disabled).toBe(false)
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('posts the decision with the trimmed reason and reports back', async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ ...approval, status: 'rejected' }), { status: 200 }))
    vi.stubGlobal('fetch', fetchMock)
    const onDecided = vi.fn()
    const user = userEvent.setup()
    render(<ApprovalForm approval={approval} onDecided={onDecided} />)
    await user.type(screen.getByLabelText(/reason/i), '  timing does not match  ')
    await user.click(screen.getByRole('button', { name: /reject/i }))
    await waitFor(() => expect(onDecided).toHaveBeenCalled())
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit]
    expect(url).toBe('/api/approvals/APR-0003')
    expect(init.method).toBe('POST')
    expect(JSON.parse(String(init.body))).toEqual({ decision: 'reject', reason: 'timing does not match' })
  })

  it('shows a friendly message when the approval was already decided (409)', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        new Response(JSON.stringify({ error: { code: 'already_decided', message: 'already decided' } }), { status: 409 }),
      ),
    )
    const user = userEvent.setup()
    render(<ApprovalForm approval={approval} onDecided={() => {}} />)
    await user.type(screen.getByLabelText(/reason/i), 'looks right to me')
    await user.click(screen.getByRole('button', { name: /approve/i }))
    expect((await screen.findByRole('alert')).textContent).toMatch(/already decided/i)
  })

  it('reasonError enforces 5–500 chars', () => {
    expect(reasonError('')).toMatch(/required/)
    expect(reasonError('   abc ')).toMatch(/at least 5/)
    expect(reasonError('abcde')).toBeNull()
    expect(reasonError('x'.repeat(501))).toMatch(/at most 500/)
  })
})

describe('verification chart data', () => {
  const v = incident.verifications![0]! as Verification

  it('builds one series per samples key with the pre-action point first, x in seconds since the action', () => {
    const series = buildChartSeries(v, incident.plans![0])
    expect(series.map((s) => s.key)).toEqual(['orders.health', 'orders.p95_ms'])
    const p95 = series[1]!
    expect(p95.service).toBe('orders')
    expect(p95.signal).toBe('p95_ms')
    expect(p95.pre).toBe(140)
    expect(p95.threshold).toBe(99.6)
    expect(p95.points).toEqual([
      { t: 0, before: 140 },
      { t: 5, after: 86 },
      { t: 10, after: 84 },
    ])
    const health = series[0]!
    expect(health.pre).toBe(1) // "healthy" → 1.0
    expect(health.threshold).toBeNull()
    expect(health.points).toEqual([{ t: 0, before: 1 }, { t: 5, after: 1 }])
  })

  it('works without pre_action (relative to started_at) and drops non-numeric samples', () => {
    const series = buildChartSeries({
      ...v,
      pre_action: null,
      samples: { 'gateway.error_rate': [['2026-12-05T10:16:50Z', 0.02], ['bad-ts', 1]] },
    })
    expect(series).toHaveLength(1)
    expect(series[0]!.pre).toBeNull()
    expect(series[0]!.points).toEqual([{ t: 10, after: 0.02 }])
  })

  it('toNumber maps health strings', () => {
    expect(toNumber('healthy')).toBe(1)
    expect(toNumber('unhealthy')).toBe(0)
    expect(toNumber('12.5')).toBe(12.5)
    expect(toNumber('n/a')).toBeNull()
    expect(toNumber(null)).toBeNull()
  })
})

describe('live filters', () => {
  const actions = new Set(['ACT-0007'])

  it('refetches the detail only for events about this incident', () => {
    expect(detailEventMatches(msg('incident.updated', { id: 'INC-0004' }), 'INC-0004', actions)).toBe(true)
    expect(detailEventMatches(msg('incident.updated', { id: 'INC-0005' }), 'INC-0004', actions)).toBe(false)
    expect(detailEventMatches(msg('approval.requested', { incident_id: 'INC-0004' }), 'INC-0004', actions)).toBe(true)
    expect(detailEventMatches(msg('approval.requested', { incident_id: 'INC-0009' }), 'INC-0004', actions)).toBe(false)
    expect(detailEventMatches(msg('action.executed', { incident_id: 'INC-0004' }), 'INC-0004', actions)).toBe(true)
    expect(detailEventMatches(msg('action.executed', { incident_id: 'INC-0002' }), 'INC-0004', actions)).toBe(false)
    expect(detailEventMatches(msg('verification.update', { action_id: 'ACT-0007' }), 'INC-0004', actions)).toBe(true)
    expect(detailEventMatches(msg('verification.update', { action_id: 'ACT-0099' }), 'INC-0004', actions)).toBe(false)
    expect(
      detailEventMatches(msg('verification.update', { action_id: 'ACT-0099', incident_id: 'INC-0004' }), 'INC-0004', actions),
    ).toBe(true)
    expect(detailEventMatches(msg('metrics.tick', { id: 'INC-0004' }), 'INC-0004', actions)).toBe(false)
    expect(detailEventMatches(msg('incident.updated', null), 'INC-0004', actions)).toBe(false)
  })

  it('filters agent.trace by incident_id and merges live items by seq', () => {
    expect(traceEventMatches(msg('agent.trace', { incident_id: 'INC-0004', seq: 1 }), 'INC-0004')).toBe(true)
    expect(traceEventMatches(msg('agent.trace', { incident_id: 'INC-0003', seq: 1 }), 'INC-0004')).toBe(false)
    const t = (seq: number, step = 's') => ({ seq, ts: '', agent: 'investigator', step, ok: true })
    expect(mergeTrace([t(2), t(1)], [t(2, 'dup'), t(3)]).map((x) => [x.seq, x.step])).toEqual([
      [1, 's'],
      [2, 's'],
      [3, 's'],
    ])
  })

  it('overlays live verification updates only while the fetched copy is pending', () => {
    const base = incident.verifications![0]!
    const live = { ...base, elapsed_s: 30 }
    expect(mergeVerifications([base], { [base.id]: live })[0]!.elapsed_s).toBe(30)
    const done = { ...base, outcome: 'success' }
    expect(mergeVerifications([done], { [base.id]: live })[0]!.outcome).toBe('success')
    const fresh = { ...base, id: 'VER-0005' }
    expect(mergeVerifications([], { 'VER-0005': fresh }).map((v) => v.id)).toEqual(['VER-0005'])
  })
})

describe('timeline stages', () => {
  it('marks stages done up to the latest kind seen', () => {
    const s = stageStatuses(incident.timeline!, 'VERIFYING')
    expect(s.detected).toBe('done')
    expect(s.investigating).toBe('done')
    expect(s.executed).toBe('current')
    expect(s.resolved).toBe('todo')
    const esc = stageStatuses([{ ts: '', kind: 'diagnosed', message: '' }], 'ESCALATED')
    expect(esc.diagnosed).toBe('failed')
  })

  it('labels every known step with its PDSA stage (D-085)', () => {
    expect(['detected', 'diagnosed', 'planned', 'approved'].map(pdsaStage)).toEqual(['Plan', 'Plan', 'Plan', 'Plan'])
    expect(pdsaStage('executed')).toBe('Do')
    expect(['verifying', 'verified', 'verification_failed'].map(pdsaStage)).toEqual(['Study', 'Study', 'Study'])
    expect(['resolved', 'undone', 'escalated'].map(pdsaStage)).toEqual(['Act', 'Act', 'Act'])
    expect(pdsaStage('something_new')).toBeNull()
  })
})
