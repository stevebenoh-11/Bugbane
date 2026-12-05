import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { calls, mockFetch } from '../test/fetchMock'
import { POLL_MS, liveHub, useLiveQuery } from './live'

/** A WebSocket the test drives by hand: open(), message(), drop(). */
class FakeSocket {
  static last: FakeSocket | null = null
  onopen: (() => void) | null = null
  onclose: (() => void) | null = null
  onmessage: ((ev: { data: string }) => void) | null = null
  onerror: (() => void) | null = null
  readonly url: string
  constructor(url: string) {
    this.url = url
    FakeSocket.last = this
  }
  close(): void {
    this.onclose?.()
  }
  open(): void {
    this.onopen?.()
  }
  message(type: string, data: unknown = {}): void {
    this.onmessage?.({ data: JSON.stringify({ type, ts: '2026-12-05T10:00:00Z', data }) })
  }
}

async function flush(ms = 0) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })
}

describe('useLiveQuery', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.stubGlobal('WebSocket', FakeSocket)
  })
  afterEach(() => {
    liveHub.stop()
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('loads once, then polls every 5 s while the socket is down', async () => {
    let n = 0
    const fetch = mockFetch({ '/api/incidents': () => new Response(JSON.stringify({ items: [], total: ++n })) })
    const { result } = renderHook(() => useLiveQuery<{ total: number }>('/api/incidents'))
    expect(result.current.loading).toBe(true)
    await flush()
    expect(result.current.loading).toBe(false)
    expect(result.current.data?.total).toBe(1)

    await flush(POLL_MS)
    expect(result.current.data?.total).toBe(2)
    await flush(POLL_MS)
    expect(calls(fetch)).toHaveLength(3)
  })

  it('stops polling while live and refetches (debounced) on matching events only', async () => {
    const fetch = mockFetch({ '/api/approvals': { items: [], total: 0 } })
    liveHub.start()
    const socket = FakeSocket.last
    expect(socket).not.toBeNull()
    await act(async () => socket?.open())

    renderHook(() =>
      useLiveQuery('/api/approvals', {
        events: ['approval.requested'],
        filter: (msg) => (msg.data as { incident_id?: string }).incident_id === 'INC-0001',
      }),
    )
    await flush()
    expect(calls(fetch)).toHaveLength(1)

    await flush(POLL_MS * 3) // live: no polling
    expect(calls(fetch)).toHaveLength(1)

    await act(async () => {
      socket?.message('metrics.tick') // wrong type
      socket?.message('approval.requested', { incident_id: 'INC-0002' }) // filtered out
    })
    await flush(1000)
    expect(calls(fetch)).toHaveLength(1)

    await act(async () => {
      socket?.message('approval.requested', { incident_id: 'INC-0001' })
      socket?.message('approval.requested', { incident_id: 'INC-0001' })
    })
    await flush(299)
    expect(calls(fetch)).toHaveLength(1) // still debouncing
    await flush(1)
    expect(calls(fetch)).toHaveLength(2) // two events → one refetch
  })

  it('refetches after the socket reconnects', async () => {
    const fetch = mockFetch({ '/api/kb': { items: [], total: 0 } })
    liveHub.start()
    await act(async () => FakeSocket.last?.open())
    renderHook(() => useLiveQuery('/api/kb'))
    await flush()
    expect(calls(fetch)).toHaveLength(1)

    await act(async () => FakeSocket.last?.close()) // drop → hub schedules a reconnect after 1 s
    await flush(1000)
    await act(async () => FakeSocket.last?.open())
    await flush()
    // one refetch on reconnect (plus at most one poll that ran while the socket was down)
    expect(calls(fetch).length).toBeGreaterThanOrEqual(2)
    expect(calls(fetch).length).toBeLessThanOrEqual(3)
  })

  it('keeps the error and clears data when the path changes; ignores stale responses', async () => {
    let resolveSlow: ((r: Response) => void) | null = null
    mockFetch({
      '/api/slow': () => {
        throw new Error('unused')
      },
      '/api/eval/latest': () => new Response(JSON.stringify({ error: { code: 'not_found', message: 'no run' } }), { status: 404 }),
      '/api/a': () => new Response(JSON.stringify({ v: 'a' })),
    })
    // Make /api/a slow for the first call only.
    const original = globalThis.fetch
    vi.stubGlobal(
      'fetch',
      vi.fn((input: string, init?: RequestInit) =>
        input === '/api/a' && resolveSlow === null
          ? new Promise<Response>((r) => {
              resolveSlow = r
            })
          : original(input, init),
      ),
    )

    const { result, rerender } = renderHook(({ path }) => useLiveQuery<{ v: string }>(path), {
      initialProps: { path: '/api/a' as string | null },
    })
    rerender({ path: '/api/eval/latest' })
    await flush()
    expect(result.current.error?.status).toBe(404)
    expect(result.current.error?.code).toBe('not_found')

    // The stale /api/a response arrives late and must not overwrite the current path's state.
    await act(async () => resolveSlow?.(new Response(JSON.stringify({ v: 'stale' }))))
    await flush()
    expect(result.current.data).toBeUndefined()

    rerender({ path: null })
    expect(result.current.loading).toBe(false)
    expect(result.current.error).toBeUndefined()
  })
})
