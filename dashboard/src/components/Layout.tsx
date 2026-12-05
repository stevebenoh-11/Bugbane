import { useEffect, useState } from 'react'
import { NavLink, Outlet } from 'react-router'
import { ApiError, api, type ListResponse } from '../api/client'
import type { Approval, AutonomyMode, AutonomySetting, Health } from '../api/types'
import { useAuth } from '../auth/auth'
import { fmtPct } from '../lib/format'
import { useLiveQuery, useLiveStatus, type LiveStatus } from '../live/live'
import { LlmToggle } from './LlmToggle'

const HEALTH_REFRESH_MS = 15000

const NAV: { to: string; label: string; end?: boolean }[] = [
  { to: '/', label: 'Overview', end: true },
  { to: '/incidents', label: 'Incidents' },
  { to: '/approvals', label: 'Approvals' },
  { to: '/chaos', label: 'Chaos Lab' },
  { to: '/security', label: 'Security' },
  { to: '/kb', label: 'Knowledge base' },
  { to: '/eval', label: 'Evaluation' },
  { to: '/audit', label: 'Audit log' },
]

const LIVE_LABEL: Record<LiveStatus, { text: string; cls: string; title: string }> = {
  open: { text: 'Live', cls: 'ok', title: 'WebSocket connected: updates are pushed' },
  connecting: { text: 'Connecting', cls: 'warn pulse', title: 'Connecting to /ws; polling every 5 s meanwhile' },
  closed: { text: 'Polling 5s', cls: 'bad', title: 'WebSocket down: polling every 5 s' },
}

function LiveIndicator() {
  const status = useLiveStatus()
  const l = LIVE_LABEL[status]
  return (
    <span className="topbar-group" title={l.title} data-testid="live-status">
      <span className={`dot ${l.cls}`} />
      {l.text}
    </span>
  )
}

const COMPONENT_DOT: Record<string, string> = { ok: 'ok', degraded: 'warn', down: 'bad', disabled: '', unknown: '' }

function ComponentDots({ health }: { health: Health | undefined }) {
  if (!health) return null
  const entries = Object.entries(health.components)
  return (
    <span className="topbar-group" aria-label="Component health">
      {entries.map(([name, st]) => (
        <span key={name} className="topbar-group" title={`${name}: ${st ?? 'unknown'}`}>
          <span className={`dot ${COMPONENT_DOT[st ?? 'unknown'] ?? ''}`} />
          {name}
        </span>
      ))}
    </span>
  )
}

const MODES: { mode: AutonomyMode; title: string }[] = [
  { mode: 'off', title: 'Recommend only: no action runs' },
  { mode: 'suggest', title: 'Every action needs approval' },
  { mode: 'auto', title: 'Policy tiers apply (T1 automatic)' },
]

function AutonomyToggle() {
  const { can } = useAuth()
  const isAdmin = can('admin')
  const q = useLiveQuery<AutonomySetting>('/api/settings/autonomy', {
    events: ['health.update'],
    pollMs: HEALTH_REFRESH_MS,
  })
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const handleSet = async (mode: AutonomyMode) => {
    if (!isAdmin || mode === q.data?.mode) return
    setSaving(true)
    setError(null)
    try {
      await api<AutonomySetting>('/api/settings/autonomy', { method: 'PUT', body: { mode } })
      q.reload()
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e))
    } finally {
      setSaving(false)
    }
  }

  const current = q.data?.mode
  const by = q.data?.updated_by ? ` (set by ${q.data.updated_by})` : ''
  return (
    <span className="topbar-group">
      <span title={isAdmin ? 'Autonomy mode (admin)' : 'Autonomy mode: only an admin can change it'}>
        Autonomy
      </span>
      <span className="segmented" role="group" aria-label="Autonomy mode">
        {MODES.map(({ mode, title }) => (
          <button
            key={mode}
            type="button"
            className={current === mode ? 'on' : ''}
            aria-pressed={current === mode}
            disabled={!isAdmin || saving || !current}
            title={isAdmin ? title + by : `${title}${by}. Read-only: admin role required.`}
            onClick={() => void handleSet(mode)}
          >
            {mode}
          </button>
        ))}
      </span>
      {error && (
        <span className="bad" role="alert" title={error}>
          failed
        </span>
      )}
    </span>
  )
}

function useHealth() {
  const q = useLiveQuery<Health>('/api/health', {
    events: ['health.update', 'incident.created', 'incident.updated'],
    pollMs: HEALTH_REFRESH_MS,
  })
  const { reload } = q
  // The brain has no `health.update` publisher yet: refresh on a slow timer even while live.
  useEffect(() => {
    const id = setInterval(reload, HEALTH_REFRESH_MS)
    return () => clearInterval(id)
  }, [reload])
  return q
}

function StatusBanners({ health, error }: { health: Health | undefined; error: ApiError | undefined }) {
  if (error && !health) {
    return (
      <div className="banner banner-bad" role="alert">
        <strong>BRAIN UNREACHABLE</strong>
        <span>/api/health failed ({error.message}). Showing the last data received.</span>
      </div>
    )
  }
  if (!health) return null
  const llm = health.components.llm
  const degraded = health.degraded_mode === true || llm === 'disabled' || llm === 'degraded' || llm === 'down'
  const learning = health.baseline?.state === 'learning'
  return (
    <>
      {health.status === 'down' && (
        <div className="banner banner-bad" role="alert">
          <strong>SENTINEL DOWN</strong>
          <span>One or more core components are down; see the status dots above.</span>
        </div>
      )}
      {degraded && (
        <div className="banner banner-warn" role="status" data-testid="degraded-banner">
          <strong>DEGRADED MODE</strong>
          <span>
            {llm === 'disabled'
              ? 'LLM disabled: root-cause analysis runs on the deterministic fallback.'
              : llm === 'down'
                ? 'LLM outage: root-cause analysis runs on the deterministic fallback.'
                : llm === 'degraded'
                ? 'LLM unavailable or daily budget spent: root-cause analysis runs on the deterministic fallback.'
                : 'Root-cause analysis is running on the deterministic fallback.'}{' '}
            Detection, policy, remediation and verification work as normal.
          </span>
        </div>
      )}
      {learning && (
        <div className="banner banner-info" role="status">
          <strong>LEARNING BASELINE</strong>
          <span>
            Detectors are warming up ({fmtPct(health.baseline?.progress ?? 0)}). Anomalies are not raised until
            the baseline is ready.
          </span>
        </div>
      )}
    </>
  )
}

export function Layout() {
  const { user, authRequired, logout } = useAuth()
  const health = useHealth()
  const pending = useLiveQuery<ListResponse<Approval>>('/api/approvals?pending=true&limit=1', {
    events: ['approval.requested', 'incident.updated', 'action.executed'],
  })
  const pendingCount = pending.data?.total ?? 0

  return (
    <div className="shell">
      <aside className="sidebar">
        <div className="brand">
          <span className="brand-mark" aria-hidden="true" />
          SENTINEL
        </div>
        <nav className="nav" aria-label="Main">
          {NAV.map((item) => (
            <NavLink key={item.to} to={item.to} end={item.end}>
              <span>{item.label}</span>
              {item.to === '/approvals' && pendingCount > 0 && (
                <span className="nav-count" aria-label={`${pendingCount} pending`}>
                  {pendingCount}
                </span>
              )}
            </NavLink>
          ))}
        </nav>
        <div className="sidebar-foot">
          {health.data ? `brain ${health.data.version} · ${health.data.status}` : 'brain …'}
        </div>
      </aside>

      <header className="topbar">
        <LiveIndicator />
        <ComponentDots health={health.data} />
        <span className="topbar-spacer" />
        <LlmToggle onChanged={health.reload} />
        <AutonomyToggle />
        <span className="topbar-group">
          {user && (
            <span>
              <strong style={{ color: 'var(--text)' }}>{user.username}</strong> · {user.role}
            </span>
          )}
          {authRequired ? (
            <button type="button" className="btn btn-sm" onClick={logout}>
              Log out
            </button>
          ) : (
            <span title="The brain runs without auth secrets (D-045)">auth off</span>
          )}
        </span>
      </header>

      <main className="main">
        <div className="page">
          <StatusBanners health={health.data} error={health.error} />
          <Outlet />
        </div>
      </main>
    </div>
  )
}
