import { vi } from 'vitest'

export type Route = unknown | ((url: string, init?: RequestInit) => Response)

export function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

export function apiError(status: number, code: string, message = code): Response {
  return json({ error: { code, message, details: {} } }, status)
}

/**
 * Replace global fetch. Each request goes to the route with the longest key that prefixes its URL;
 * a route is a JSON body (200) or a function returning a Response. Unmatched URLs answer 404.
 */
export function mockFetch(routes: Record<string, Route>) {
  const fn = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
    const key = Object.keys(routes)
      .filter((k) => url.startsWith(k))
      .sort((a, b) => b.length - a.length)[0]
    if (key === undefined) return Promise.resolve(apiError(404, 'not_found'))
    const route = routes[key]
    return Promise.resolve(typeof route === 'function' ? (route as (u: string, i?: RequestInit) => Response)(url, init) : json(route))
  })
  vi.stubGlobal('fetch', fn)
  return fn
}

/** URLs fetched so far (in order). */
export function calls(fn: ReturnType<typeof mockFetch>): string[] {
  return fn.mock.calls.map(([input]) => String(input))
}
