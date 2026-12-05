import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { ReactNode } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { AuthProvider } from '../auth/auth'
import { liveHub } from '../live/live'
import { apiError, json, mockFetch } from '../test/fetchMock'
import { LlmToggle } from './LlmToggle'

// No stored token + a successful auth probe = auth disabled: the local user is admin.
function wrap(children: ReactNode) {
  return <AuthProvider>{children}</AuthProvider>
}

const MOCK = { provider: 'mock', configured: 'mock', status: 'ok', degraded_reason: null }

afterEach(() => {
  liveHub.stop()
})

describe('LlmToggle', () => {
  it('shows the active provider and lets an admin simulate an outage, then restore it', async () => {
    const user = userEvent.setup()
    const onChanged = vi.fn()
    let current: Record<string, unknown> = MOCK
    const puts: unknown[] = []
    mockFetch({
      '/api/settings/autonomy': { mode: 'auto', updated_by: null, updated_at: null },
      '/api/settings/llm': (_url: string, init?: RequestInit) => {
        if (init?.method === 'PUT') {
          const body = JSON.parse(String(init.body)) as { provider: string }
          puts.push(body)
          current =
            body.provider === 'broken'
              ? { ...MOCK, provider: 'broken', status: 'down', degraded_reason: 'simulated_outage' }
              : MOCK
        }
        return json(current)
      },
    })
    render(wrap(<LlmToggle onChanged={onChanged} />))
    const on = await screen.findByRole('button', { name: 'on' })
    expect(on.getAttribute('aria-pressed')).toBe('true')

    const outage = screen.getByRole('button', { name: 'outage' })
    await waitFor(() => expect(outage.hasAttribute('disabled')).toBe(false))
    await user.click(outage)
    await waitFor(() => expect(screen.getByRole('button', { name: 'outage' }).getAttribute('aria-pressed')).toBe('true'))
    expect(puts).toEqual([{ provider: 'broken' }])
    expect(onChanged).toHaveBeenCalledTimes(1)

    await user.click(screen.getByRole('button', { name: 'on' }))
    await waitFor(() => expect(screen.getByRole('button', { name: 'on' }).getAttribute('aria-pressed')).toBe('true'))
    expect(puts).toEqual([{ provider: 'broken' }, { provider: 'default' }])
  })

  it('renders nothing when the brain has no LLM setting endpoint', async () => {
    mockFetch({
      '/api/settings/autonomy': { mode: 'auto', updated_by: null, updated_at: null },
      '/api/settings/llm': () => apiError(404, 'not_found'),
    })
    render(wrap(<LlmToggle />))
    await new Promise((r) => setTimeout(r, 20))
    expect(screen.queryByTestId('llm-toggle')).toBeNull()
  })

  it('reports a failed switch', async () => {
    const user = userEvent.setup()
    mockFetch({
      '/api/settings/autonomy': { mode: 'auto', updated_by: null, updated_at: null },
      '/api/settings/llm': (_url: string, init?: RequestInit) =>
        init?.method === 'PUT' ? apiError(503, 'dependency_unavailable', 'audit log down') : json(MOCK),
    })
    render(wrap(<LlmToggle />))
    const off = await screen.findByRole('button', { name: 'off' })
    await waitFor(() => expect(off.hasAttribute('disabled')).toBe(false))
    await user.click(off)
    expect((await screen.findByRole('alert')).getAttribute('title')).toBe('audit log down')
  })
})
