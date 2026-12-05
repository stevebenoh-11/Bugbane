import { Link, useNavigate, useSearchParams } from 'react-router'
import type { ListResponse } from '../api/client'
import { CLOSED_STATES, INCIDENT_STATES, type IncidentSummary } from '../api/types'
import { Skeleton } from '../components/Skeleton'
import {
  Bar,
  Card,
  Empty,
  ErrorBanner,
  RelativeTime,
  SeverityBadge,
  StateBadge,
  fmtDuration,
} from '../components/ui'
import { humanize } from '../lib/format'
import { useLiveQuery } from '../live/live'

const ACTIVE = INCIDENT_STATES.filter((s) => !CLOSED_STATES.includes(s))

const FILTERS: { key: string; label: string; states: readonly string[] }[] = [
  { key: 'all', label: 'All', states: [] },
  { key: 'active', label: 'Active', states: ACTIVE },
  ...INCIDENT_STATES.map((s) => ({ key: s, label: humanize(s), states: [s] })),
]

function priorityTitle(i: IncidentSummary): string {
  const b = i.priority_breakdown
  if (!b) return 'Priority 0–100 = 35·severity + 25·criticality + 20·blast radius + 20·user-facing'
  const part = (k: keyof typeof b) => (b[k] ?? 0).toFixed(1)
  return `severity ${part('severity')} + criticality ${part('criticality')} + blast radius ${part('blast_radius')} + user-facing ${part('user_facing')}`
}

function incidentsPath(filterKey: string): string {
  const f = FILTERS.find((x) => x.key === filterKey) ?? FILTERS[0]
  const states = f?.states ?? []
  const q = states.length ? `&state=${states.join(',')}` : ''
  return `/api/incidents?sort=priority&limit=200${q}`
}

export default function IncidentsPage() {
  const [params, setParams] = useSearchParams()
  const navigate = useNavigate()
  const filter = params.get('state') ?? 'all'
  const q = useLiveQuery<ListResponse<IncidentSummary>>(incidentsPath(filter), {
    events: ['incident.created', 'incident.updated'],
  })
  const items = q.data?.items ?? []

  return (
    <>
      <div className="page-head">
        <h1>Incidents</h1>
        <span className="muted">sorted by priority score{q.data ? ` · ${q.data.total} total` : ''}</span>
      </div>
      <div className="filters" role="group" aria-label="Filter by state">
        {FILTERS.map((f) => (
          <button
            key={f.key}
            type="button"
            className={filter === f.key ? 'on' : ''}
            aria-pressed={filter === f.key}
            onClick={() => setParams(f.key === 'all' ? {} : { state: f.key })}
          >
            {f.label}
          </button>
        ))}
      </div>
      <ErrorBanner error={q.error} />
      <Card title="Incident queue" className="flush">
        {q.loading && !q.data ? (
          <div className="card-body">
            <Skeleton rows={6} />
          </div>
        ) : items.length === 0 ? (
          <Empty>No incidents match this filter.</Empty>
        ) : (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th className="right">Priority</th>
                  <th>Incident</th>
                  <th>Severity</th>
                  <th>State</th>
                  <th>Root service</th>
                  <th style={{ width: 170 }}>Confidence</th>
                  <th>Age</th>
                  <th className="right">MTTD</th>
                  <th className="right">MTTR</th>
                </tr>
              </thead>
              <tbody>
                {items.map((i) => (
                  <tr
                    key={i.id}
                    style={{ cursor: 'pointer' }}
                    onClick={(e) => {
                      if ((e.target as HTMLElement).closest('a')) return
                      void navigate(`/incidents/${i.id}`)
                    }}
                  >
                    <td className="right num" title={priorityTitle(i)}>
                      <strong>{i.priority_score === null ? '—' : Math.round(i.priority_score)}</strong>
                    </td>
                    <td>
                      <Link to={`/incidents/${i.id}`} className="mono">
                        {i.id}
                      </Link>{' '}
                      {i.title}
                      {i.security_flag && (
                        <span className="badge tone-bad" style={{ marginLeft: 6 }} title="Quarantined telemetry">
                          security
                        </span>
                      )}
                      {i.degraded_mode && (
                        <span className="badge tone-warn" style={{ marginLeft: 6 }} title="RCA by deterministic fallback">
                          fallback
                        </span>
                      )}
                    </td>
                    <td>
                      <SeverityBadge severity={i.severity} />
                    </td>
                    <td>
                      <StateBadge state={i.state} />
                    </td>
                    <td>
                      {i.root_service ?? <span className="muted">—</span>}
                      {i.category && <div className="muted small">{humanize(i.category)}</div>}
                    </td>
                    <td>
                      <Bar value={i.confidence} />
                    </td>
                    <td>
                      <RelativeTime ts={i.opened_at} />
                    </td>
                    <td className="right num">{fmtDuration(i.mttd_s)}</td>
                    <td className="right num">{fmtDuration(i.mttr_s)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </>
  )
}
