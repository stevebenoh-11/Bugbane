// Auth (contract for every page): JWT login, role checks (viewer < operator < admin, docs/API.md).
// The token lives in sessionStorage; any 401 logs out. When the brain runs without auth secrets
// (D-045) every request works without a token and `authRequired` is false.
import { createContext, use, useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'
import { ApiError, api, getToken, setToken, setUnauthorizedHandler } from '../api/client'
import { liveHub } from '../live/live'

export type Role = 'viewer' | 'operator' | 'admin'

export interface User {
  username: string
  role: Role
}

interface LoginResponse {
  access_token: string
  token_type: string
  expires_in: number
  user: User
}

export interface AuthState {
  user: User | null
  /** false when the brain answers without a token (auth disabled, D-045). */
  authRequired: boolean
  ready: boolean
  login: (username: string, password: string) => Promise<void>
  logout: () => void
  /** True when the signed-in user has at least `role`. */
  can: (role: Role) => boolean
}

const RANK: Record<Role, number> = { viewer: 0, operator: 1, admin: 2 }
const USER_KEY = 'sentinel.user'
const ANONYMOUS: User = { username: 'local', role: 'admin' }

const AuthContext = createContext<AuthState | null>(null)

function storedUser(): User | null {
  const raw = sessionStorage.getItem(USER_KEY)
  if (!raw || !getToken()) return null
  try {
    return JSON.parse(raw) as User
  } catch {
    return null
  }
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(storedUser)
  const [authRequired, setAuthRequired] = useState(true)
  const [ready, setReady] = useState(false)

  const logout = useCallback(() => {
    setToken(null)
    sessionStorage.removeItem(USER_KEY)
    setUser(null)
    liveHub.stop()
  }, [])

  useEffect(() => {
    setUnauthorizedHandler(() => {
      if (getToken()) logout()
    })
    return () => setUnauthorizedHandler(null)
  }, [logout])

  // Probe once: does the brain require a token? `GET /api/auth/config` is public, so the login
  // page does not log a 401. An older brain without it: a viewer route answers 401 when it does.
  useEffect(() => {
    let cancelled = false
    api<{ auth_required?: unknown }>('/api/auth/config')
      .then((c) => {
        if (typeof c?.auth_required !== 'boolean') throw new Error('no auth config')
        if (!c.auth_required) return undefined
        throw new ApiError(401, 'unauthenticated', 'login required')
      })
      .catch((e: unknown) =>
        e instanceof ApiError && e.status === 401 ? Promise.reject(e) : api('/api/settings/autonomy'),
      )
      .then(() => {
        if (cancelled) return
        if (!getToken()) {
          setAuthRequired(false)
          setUser(ANONYMOUS)
        }
      })
      .catch((e: unknown) => {
        if (!cancelled && e instanceof ApiError && e.status === 401) setAuthRequired(true)
      })
      .finally(() => {
        if (!cancelled) setReady(true)
      })
    return () => {
      cancelled = true
    }
  }, [])

  useEffect(() => {
    if (user) liveHub.start()
  }, [user])

  const login = useCallback(async (username: string, password: string) => {
    const res = await api<LoginResponse>('/api/auth/login', { body: { username, password } })
    setToken(res.access_token)
    sessionStorage.setItem(USER_KEY, JSON.stringify(res.user))
    setUser(res.user)
    liveHub.restart()
  }, [])

  const value = useMemo<AuthState>(
    () => ({
      user,
      authRequired,
      ready,
      login,
      logout,
      can: (role: Role) => (user ? RANK[user.role] >= RANK[role] : false),
    }),
    [user, authRequired, ready, login, logout],
  )
  return <AuthContext value={value}>{children}</AuthContext>
}

// The context hook lives beside its provider (standard pattern); fast refresh reloads this module fully.
// oxlint-disable-next-line react/only-export-components
export function useAuth(): AuthState {
  const ctx = use(AuthContext)
  if (!ctx) throw new Error('useAuth outside <AuthProvider>')
  return ctx
}
