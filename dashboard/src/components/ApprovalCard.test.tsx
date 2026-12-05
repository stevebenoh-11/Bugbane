import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { ReactNode } from 'react'
import { MemoryRouter } from 'react-router'
import { describe, expect, it, vi } from 'vitest'
import { AuthProvider } from '../auth/auth'
import { REASON_MAX, isExpired, validateReason } from '../lib/approval'
import { approval } from '../test/fixtures'
import { apiError, calls, json, mockFetch } from '../test/fetchMock'
import { ApprovalCard } from './ApprovalCard'

// Without a stored token the auth probe succeeding means "auth disabled": the local user is admin.
function wrap(children: ReactNode) {
  return (
    <AuthProvider>
      <MemoryRouter>{children}</MemoryRouter>
    </AuthProvider>
  )
}

describe('validateReason', () => {
  it('requires 5–500 characters (trimmed)', () => {
    expect(validateReason('')).toMatch(/required/)
    expect(validateReason('   ')).toMatch(/required/)
    expect(validateReason('ok')).toMatch(/at least 5/)
    expect(validateReason('  four  ')).toMatch(/at least 5/)
    expect(validateReason('looks right')).toBeNull()
    expect(validateReason('x'.repeat(REASON_MAX))).toBeNull()
    expect(validateReason('x'.repeat(REASON_MAX + 1))).toMatch(/at most 500/)
  })

  it('detects expiry', () => {
    const now = Date.parse('2026-12-05T10:30:00Z')
    expect(isExpired('2026-12-05T10:29:59Z', now)).toBe(true)
    expect(isExpired('2026-12-05T10:30:01Z', now)).toBe(false)
  })
})

describe('ApprovalCard', () => {
  it('shows the full card: what, why, evidence, blast radius, rollback plan, dry run', async () => {
    mockFetch({ '/api/settings/autonomy': { mode: 'auto' } })
    render(wrap(<ApprovalCard approval={approval()} />))
    expect(screen.getAllByText('rollback_deployment').length).toBeGreaterThan(0)
    expect(screen.getByText(/deployed 3 min before/)).toBeTruthy()
    expect(screen.getByText('EV-0041')).toBeTruthy()
    expect(screen.getByText('redeploy payments v2')).toBeTruthy()
    expect(screen.getByText('sentinel-payments-1')).toBeTruthy()
    expect(screen.getByText(/expires in \d+:\d\d/)).toBeTruthy()
    expect(await screen.findByRole('button', { name: 'Approve' })).toBeTruthy()
  })

  it('refuses to submit without a valid reason, then posts decision + reason', async () => {
    const user = userEvent.setup()
    const onDecided = vi.fn()
    const fetch = mockFetch({
      '/api/settings/autonomy': { mode: 'auto' },
      '/api/approvals/APR-0003': (_url: string, init?: RequestInit) =>
        json({ ...approval(), status: 'approved', ...JSON.parse(String(init?.body)) }),
    })
    render(wrap(<ApprovalCard approval={approval()} onDecided={onDecided} />))

    await user.click(await screen.findByRole('button', { name: 'Approve' }))
    expect(screen.getByText(/A reason is required/)).toBeTruthy()
    expect(calls(fetch).filter((u) => u.startsWith('/api/approvals'))).toHaveLength(0)

    await user.type(screen.getByRole('textbox'), 'abc')
    await user.click(screen.getByRole('button', { name: 'Reject' }))
    expect(screen.getByText(/at least 5/)).toBeTruthy()
    expect(calls(fetch).filter((u) => u.startsWith('/api/approvals'))).toHaveLength(0)

    await user.type(screen.getByRole('textbox'), 'def timing matches EV-0041')
    await user.click(screen.getByRole('button', { name: 'Approve' }))
    await waitFor(() => expect(onDecided).toHaveBeenCalledTimes(1))
    const post = fetch.mock.calls.find(([u]) => String(u) === '/api/approvals/APR-0003')
    expect(post?.[1]?.method).toBe('POST')
    expect(JSON.parse(String(post?.[1]?.body))).toEqual({
      decision: 'approve',
      reason: 'abcdef timing matches EV-0041',
    })
  })

  it('explains a 410 approval_expired response', async () => {
    const user = userEvent.setup()
    mockFetch({
      '/api/settings/autonomy': { mode: 'auto' },
      '/api/approvals/APR-0003': () => apiError(410, 'approval_expired'),
    })
    render(wrap(<ApprovalCard approval={approval()} />))
    const approve = await screen.findByRole('button', { name: 'Approve' })
    await user.type(screen.getByRole('textbox'), 'evidence is solid')
    await user.click(approve)
    expect(await screen.findByText(/approval expired: no action will run/i)).toBeTruthy()
  })

  it('disables the decision once the approval has expired', async () => {
    mockFetch({ '/api/settings/autonomy': { mode: 'auto' } })
    render(wrap(<ApprovalCard approval={approval({ expires_at: '2020-01-01T00:00:00Z' })} />))
    expect(screen.getByText('expired')).toBeTruthy()
    const approve = (await screen.findByRole('button', { name: 'Approve' })) as HTMLButtonElement
    expect(approve.disabled).toBe(true)
  })
})
