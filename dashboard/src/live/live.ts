// Live data (contract for every page): one shared WebSocket (`/ws?token=`), reconnect with backoff,
// and `useLiveQuery`, which refetches a REST resource when matching events arrive and polls every
// 5 s while the socket is down (docs/API.md "WebSocket").
import { useCallback, useEffect, useEffectEvent, useRef, useState, useSyncExternalStore } from 'react'
import { ApiError, api, wsUrl } from '../api/client'

export interface LiveMessage<D = unknown> {
  type: string
  ts: string
  data: D
}

export type LiveStatus = 'connecting' | 'open' | 'closed'
type Handler = (msg: LiveMessage) => void

export const POLL_MS = 5000
const MAX_BACKOFF_MS = 15000

class LiveHub {
  private ws: WebSocket | null = null
  private handlers = new Set<Handler>()
  private statusListeners = new Set<() => void>()
  private backoff = 1000
  private timer: ReturnType<typeof setTimeout> | null = null
  private wanted = false
  status: LiveStatus = 'closed'

  start(): void {
    this.wanted = true
    if (!this.ws) this.connect()
  }

  stop(): void {
    this.wanted = false
    if (this.timer) clearTimeout(this.timer)
    this.timer = null
    this.ws?.close()
    this.ws = null
    this.setStatus('closed')
  }

  /** Reconnect (e.g. after login, so the new token is used). */
  restart(): void {
    this.stop()
    this.start()
  }

  subscribe(handler: Handler): () => void {
    this.handlers.add(handler)
    return () => this.handlers.delete(handler)
  }

  onStatus(listener: () => void): () => void {
    this.statusListeners.add(listener)
    return () => this.statusListeners.delete(listener)
  }

  private setStatus(status: LiveStatus): void {
    if (status === this.status) return
    this.status = status
    this.statusListeners.forEach((l) => l())
  }

  private connect(): void {
    this.setStatus('connecting')
    let ws: WebSocket
    try {
      ws = new WebSocket(wsUrl())
    } catch {
      this.scheduleReconnect()
      return
    }
    this.ws = ws
    ws.onopen = () => {
      this.backoff = 1000
      this.setStatus('open')
    }
    ws.onmessage = (ev: MessageEvent) => {
      let msg: LiveMessage
      try {
        msg = JSON.parse(String(ev.data)) as LiveMessage
      } catch {
        return
      }
      this.handlers.forEach((h) => h(msg))
    }
    ws.onclose = () => {
      if (this.ws === ws) this.ws = null
      this.setStatus('closed')
      if (this.wanted) this.scheduleReconnect()
    }
    ws.onerror = () => ws.close()
  }

  private scheduleReconnect(): void {
    if (this.timer) return
    const delay = this.backoff
    this.backoff = Math.min(this.backoff * 2, MAX_BACKOFF_MS)
    this.timer = setTimeout(() => {
      this.timer = null
      if (this.wanted && !this.ws) this.connect()
    }, delay)
  }
}

export const liveHub = new LiveHub()

export function useLiveStatus(): LiveStatus {
  return useSyncExternalStore(
    (cb) => liveHub.onStatus(cb),
    () => liveHub.status,
  )
}

/** Call `handler` for every message whose `type` is in `types` (handler may change freely). */
export function useLiveEvents(types: readonly string[], handler: (msg: LiveMessage) => void): void {
  // Effect event: the subscription always calls the latest `handler` without resubscribing.
  const onMessage = useEffectEvent(handler)
  const key = types.join(',')
  useEffect(() => {
    if (!key) return
    const wanted = new Set(key.split(','))
    return liveHub.subscribe((msg) => {
      if (wanted.has(msg.type)) onMessage(msg)
    })
  }, [key])
}

export interface LiveQueryOptions {
  /** Event types that make this resource stale (refetched, debounced 300 ms). */
  events?: readonly string[]
  /** Only refetch for events this returns true for (e.g. same incident id). */
  filter?: (msg: LiveMessage) => boolean
  /** Poll interval while the socket is not open (default 5 s); 0 = never poll. */
  pollMs?: number
}

export interface LiveQuery<T> {
  data: T | undefined
  error: ApiError | undefined
  loading: boolean
  reload: () => void
}

/** GET `path` (null = idle), kept fresh by live events, polling while disconnected. */
export function useLiveQuery<T>(path: string | null, opts: LiveQueryOptions = {}): LiveQuery<T> {
  const [data, setData] = useState<T | undefined>(undefined)
  const [error, setError] = useState<ApiError | undefined>(undefined)
  const [loading, setLoading] = useState<boolean>(path !== null)
  const status = useLiveStatus()
  const seq = useRef(0)

  // A new path starts from a clean slate (React's "adjust state on prop change" pattern, no effect).
  const [prevPath, setPrevPath] = useState(path)
  if (path !== prevPath) {
    setPrevPath(path)
    setData(undefined)
    setError(undefined)
    setLoading(path !== null)
  }

  // Only the latest request may write state (`seq`), so a slow old response never overwrites a newer one.
  const load = useCallback((): Promise<void> => {
    if (path === null) return Promise.resolve()
    const mine = ++seq.current
    return api<T>(path).then(
      (value) => {
        if (mine !== seq.current) return
        setData(value)
        setError(undefined)
        setLoading(false)
      },
      (e: unknown) => {
        if (mine !== seq.current) return
        setError(e instanceof ApiError ? e : new ApiError(0, 'network', String(e)))
        setLoading(false)
      },
    )
  }, [path])

  useEffect(() => {
    void load()
    // Responses for the previous path (still in flight) must not land after the path changed.
    const requests = seq
    return () => {
      requests.current++
    }
  }, [load])

  // Refetch after a reconnect: events published while the socket was down were missed.
  const wasOpen = useRef(status === 'open')
  useEffect(() => {
    const open = status === 'open'
    if (open && !wasOpen.current) void load()
    wasOpen.current = open
  }, [status, load])

  const debounce = useRef<ReturnType<typeof setTimeout> | null>(null)
  useLiveEvents(opts.events ?? [], (msg) => {
    if (opts.filter && !opts.filter(msg)) return
    if (debounce.current) clearTimeout(debounce.current)
    debounce.current = setTimeout(() => void load(), 300)
  })
  useEffect(
    () => () => {
      if (debounce.current) clearTimeout(debounce.current)
    },
    [],
  )

  const pollMs = opts.pollMs ?? POLL_MS
  useEffect(() => {
    if (status === 'open' || pollMs <= 0 || path === null) return
    const id = setInterval(() => void load(), pollMs)
    return () => clearInterval(id)
  }, [status, pollMs, path, load])

  // Stable identity, so callers can put `reload` in effect dependencies.
  const reload = useCallback(() => void load(), [load])
  return { data, error, loading, reload }
}
