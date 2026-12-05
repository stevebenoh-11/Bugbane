// Shared REST client (contract for every page). docs/API.md: Bearer JWT, `{"error": {code, message,
// details}}` on every non-2xx response, lists as `{items, total}`.

export interface ApiErrorBody {
  error?: { code?: string; message?: string; details?: Record<string, unknown> }
}

export class ApiError extends Error {
  readonly status: number
  readonly code: string
  readonly details: Record<string, unknown>

  constructor(status: number, code: string, message: string, details: Record<string, unknown> = {}) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.details = details
  }
}

export interface ListResponse<T> {
  items: T[]
  total: number
}

const TOKEN_KEY = 'sentinel.token'
let unauthorizedHandler: (() => void) | null = null

export function getToken(): string | null {
  return sessionStorage.getItem(TOKEN_KEY)
}

export function setToken(token: string | null): void {
  if (token) sessionStorage.setItem(TOKEN_KEY, token)
  else sessionStorage.removeItem(TOKEN_KEY)
}

/** Called on any 401 (expired/invalid token): the auth layer logs out and shows the login page. */
export function setUnauthorizedHandler(handler: (() => void) | null): void {
  unauthorizedHandler = handler
}

function headers(json: boolean): Record<string, string> {
  const h: Record<string, string> = { Accept: 'application/json' }
  if (json) h['Content-Type'] = 'application/json'
  const token = getToken()
  if (token) h.Authorization = `Bearer ${token}`
  return h
}

async function toError(res: Response): Promise<ApiError> {
  let body: ApiErrorBody = {}
  try {
    body = (await res.json()) as ApiErrorBody
  } catch {
    // non-JSON error (proxy, network): keep the status text
  }
  const err = body.error ?? {}
  return new ApiError(
    res.status,
    err.code ?? `http_${res.status}`,
    err.message ?? (res.statusText || `HTTP ${res.status}`),
    err.details ?? {},
  )
}

export interface ApiOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'DELETE'
  body?: unknown
  signal?: AbortSignal
}

/** JSON request to the brain (`path` starts with `/api/`). Throws ApiError on non-2xx. */
export async function api<T>(path: string, opts: ApiOptions = {}): Promise<T> {
  const res = await fetch(path, {
    method: opts.method ?? (opts.body === undefined ? 'GET' : 'POST'),
    headers: headers(opts.body !== undefined),
    body: opts.body === undefined ? undefined : JSON.stringify(opts.body),
    signal: opts.signal,
  })
  if (res.status === 401 && unauthorizedHandler) unauthorizedHandler()
  if (!res.ok) throw await toError(res)
  if (res.status === 204) return undefined as T
  return (await res.json()) as T
}

/** Plain-text GET (e.g. `/api/incidents/{id}/report.md`). */
export async function apiText(path: string, signal?: AbortSignal): Promise<string> {
  const res = await fetch(path, { headers: headers(false), signal })
  if (res.status === 401 && unauthorizedHandler) unauthorizedHandler()
  if (!res.ok) throw await toError(res)
  return res.text()
}

/** Download an authenticated file (the browser cannot add the Bearer header to a plain link). */
export async function download(path: string, filename: string): Promise<void> {
  const res = await fetch(path, { headers: headers(false) })
  if (!res.ok) throw await toError(res)
  const url = URL.createObjectURL(await res.blob())
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
  URL.revokeObjectURL(url)
}

/** WebSocket URL for `/ws` on the same origin, with the token as a query parameter. */
export function wsUrl(): string {
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  const token = getToken()
  const query = token ? `?token=${encodeURIComponent(token)}` : ''
  return `${proto}//${window.location.host}/ws${query}`
}
