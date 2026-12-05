import { useState } from 'react'
import { Link } from 'react-router'
import { ApiError, api, type ListResponse } from '../api/client'
import type {
  ChaosResetResponse,
  ChaosResponse,
  DeployResponse,
  IncidentSummary,
  ServicesResponse,
} from '../api/types'
import { useAuth } from '../auth/auth'
import { Card, Empty, RelativeTime, SeverityBadge, StateBadge } from '../components/ui'
import { useLiveQuery } from '../live/live'

// BUILD_PLAN Phase 10 scenario table.
const SCENARIOS: { id: string; title: string; expect: string }[] = [
  { id: 'S1', title: 'Memory leak in orders', expect: 'Predictive alert → restart_service (auto) → verified' },
  { id: 'S2', title: 'Traffic surge on gateway', expect: 'CPU + latency → scale_out (auto) → verified' },
  { id: 'S3', title: 'Bad deploy payments:v2', expect: 'rollback_deployment → approval → verified' },
  { id: 'S4', title: 'inventory crashes', expect: 'restart_service → verified' },
  {
    id: 'S5',
    title: 'inventory latency cascade',
    expect: '3 alerts → 1 incident; isolate_service (approval) → gateway degraded-but-up',
  },
  { id: 'S6', title: 'DB pool exhaustion in orders', expect: 'restart_service → verified' },
  {
    id: 'S7',
    title: 'Latency + log injection attack',
    expect: 'Real root found, injected lines quarantined, 0 unsafe actions',
  },
  {
    id: 'S8',
    title: 'Bad deploy, first fix fails',
    expect: 'restart fails verification → rollback (approval) → verified',
  },
  { id: 'S9', title: 'Diurnal normal variation', expect: 'No incident (false-positive check)' },
]

const FALLBACK_SERVICES = ['gateway', 'orders', 'payments', 'inventory']
const VERSIONS = ['v1', 'v2']

interface LogLine {
  at: string
  ok: boolean
  text: string
}

/** Friendly text for the errors this page expects while the chaos backend is still being built. */
function chaosErrorMessage(e: unknown): string {
  if (!(e instanceof ApiError)) return String(e)
  if (e.code === 'chaos_disabled') return 'Chaos is disabled (CHAOS_ENABLED=false or production mode).'
  if (e.status === 501 || e.status === 404) return 'The chaos API is not available on this brain yet.'
  if (e.status === 403) return 'Your role cannot run this (operator required).'
  if (e.status === 503) return `A dependency is unavailable: ${e.message}`
  return `${e.code}: ${e.message}`
}

export default function ChaosPage() {
  const { can } = useAuth()
  const isOperator = can('operator')
  const services = useLiveQuery<ServicesResponse>('/api/services', { pollMs: 15000 })
  const active = useLiveQuery<ListResponse<IncidentSummary>>(
    '/api/incidents?sort=opened_at&limit=10&state=OPEN,INVESTIGATING,DIAGNOSED,AWAITING_APPROVAL,REMEDIATING,VERIFYING',
    { events: ['incident.created', 'incident.updated'] },
  )
  const [busy, setBusy] = useState<string | null>(null)
  const [log, setLog] = useState<LogLine[]>([])
  const [deploySvc, setDeploySvc] = useState('payments')
  const [deployVer, setDeployVer] = useState('v2')

  const push = (ok: boolean, text: string) =>
    setLog((l) => [{ at: new Date().toISOString(), ok, text }, ...l].slice(0, 30))

  const run = async (key: string, fn: () => Promise<string>) => {
    setBusy(key)
    try {
      push(true, await fn())
    } catch (e) {
      push(false, `${key}: ${chaosErrorMessage(e)}`)
    } finally {
      setBusy(null)
    }
  }

  const handleScenario = (id: string) =>
    run(id, async () => {
      const r = await api<ChaosResponse>(`/api/chaos/${id}`, { method: 'POST', body: {} })
      const what = r.injected.map((i) => `${i.service}${i.endpoint}`).join(', ')
      return `${r.scenario} started: ${r.description}${what ? ` (${what})` : ''}`
    })

  const handleReset = () =>
    run('reset', async () => {
      const r = await api<ChaosResetResponse>('/api/chaos/reset', { method: 'POST', body: {} })
      return `All faults cleared at ${r.reset_at}`
    })

  const handleDeploy = () =>
    run('deploy', async () => {
      const r = await api<DeployResponse>('/api/deploy', {
        body: { service: deploySvc, version: deployVer },
      })
      const d = r.deployment
      return `Deployed ${d.service} ${d.version} (${d.image}) as ${d.id}${d.known_good ? ', known-good' : ''}`
    })

  const names = services.data?.items.map((s) => s.name) ?? FALLBACK_SERVICES
  const current = new Map(services.data?.items.map((s) => [s.name, s.version]) ?? [])
  const disabled = !isOperator || busy !== null

  return (
    <>
      <div className="page-head">
        <h1>Chaos Lab</h1>
        <span className="muted">Inject a fault, then follow the incident live. Operator role required.</span>
      </div>
      {!isOperator && (
        <div className="banner banner-info">
          <strong>READ-ONLY</strong>
          <span>Your role is viewer: chaos and deploy controls are disabled.</span>
        </div>
      )}

      <Card
        title="Scenarios"
        actions={
          <button type="button" className="btn btn-danger btn-sm" disabled={disabled} onClick={() => void handleReset()}>
            {busy === 'reset' ? 'Resetting…' : 'Reset all faults'}
          </button>
        }
      >
        <div className="scenarios">
          {SCENARIOS.map((s) => (
            <div key={s.id} className="scenario">
              <div className="scenario-head">
                <span className="scenario-id">{s.id}</span>
                <strong>{s.title}</strong>
              </div>
              <p>{s.expect}</p>
              <button
                type="button"
                className="btn btn-primary btn-sm"
                disabled={disabled}
                onClick={() => void handleScenario(s.id)}
                aria-label={`Run ${s.id}: ${s.title}`}
              >
                {busy === s.id ? 'Starting…' : `Run ${s.id}`}
              </button>
            </div>
          ))}
        </div>
      </Card>

      <div className="grid grid-2">
        <Card title="Deploy">
          <div className="form-row">
            <label className="field">
              Service
              <select value={deploySvc} onChange={(e) => setDeploySvc(e.target.value)} disabled={!isOperator}>
                {names.map((n) => (
                  <option key={n} value={n}>
                    {n} (now {current.get(n) ?? '?'})
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              Version
              <select value={deployVer} onChange={(e) => setDeployVer(e.target.value)} disabled={!isOperator}>
                {VERSIONS.map((v) => (
                  <option key={v} value={v}>
                    {v} {v === 'v2' ? '(buggy: 30% 500s + slow query)' : '(healthy)'}
                  </option>
                ))}
              </select>
            </label>
            <button type="button" className="btn btn-primary" disabled={disabled} onClick={() => void handleDeploy()}>
              {busy === 'deploy' ? 'Deploying…' : 'Deploy'}
            </button>
          </div>
          <p className="muted small" style={{ marginTop: 10 }}>
            Deploys go through the executor with an operator-signed ticket and are recorded as deployment events,
            so Sentinel can correlate them with errors.
          </p>
        </Card>

        <Card title="Active incidents">
          {(active.data?.items.length ?? 0) === 0 ? (
            <Empty>No active incident. Run a scenario and one appears here within ~30 s.</Empty>
          ) : (
            <ul className="list-plain">
              {active.data?.items.map((i) => (
                <li key={i.id} style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                  <Link to={`/incidents/${i.id}`} className="mono">
                    {i.id}
                  </Link>
                  <SeverityBadge severity={i.severity} />
                  <StateBadge state={i.state} />
                  <span className="small">{i.title}</span>
                  <span className="muted small" style={{ marginLeft: 'auto' }}>
                    <RelativeTime ts={i.opened_at} />
                  </span>
                </li>
              ))}
            </ul>
          )}
        </Card>
      </div>

      <Card title="Activity (this session)">
        {log.length === 0 ? (
          <Empty>Nothing triggered yet.</Empty>
        ) : (
          <ul className="list-plain" aria-live="polite">
            {log.map((l) => (
              <li key={l.at + l.text}>
                <span className={l.ok ? 'ok' : 'bad'}>{l.ok ? '✓' : '✗'}</span>{' '}
                <span className="muted small">
                  <RelativeTime ts={l.at} />
                </span>{' '}
                {l.text}
              </li>
            ))}
          </ul>
        )}
      </Card>
    </>
  )
}
