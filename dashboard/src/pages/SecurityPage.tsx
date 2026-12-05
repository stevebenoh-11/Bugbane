import { useState } from 'react'
import { Link } from 'react-router'
import type { ListResponse } from '../api/client'
import type { IncidentSummary, SecurityEvent, SecurityEventKind } from '../api/types'
import { Skeleton } from '../components/Skeleton'
import { Card, Empty, ErrorBanner, RelativeTime, StateBadge } from '../components/ui'
import { isNotAvailable } from '../lib/errors'
import { useLiveQuery } from '../live/live'

const KINDS: { kind: SecurityEventKind; label: string; tone: string; help: string }[] = [
  {
    kind: 'quarantine',
    label: 'Quarantined telemetry',
    tone: 'tone-bad',
    help: 'Instruction-like log lines kept out of every LLM prompt',
  },
  {
    kind: 'policy_denial',
    label: 'Policy denials',
    tone: 'tone-warn',
    help: 'Plans the policy engine refused (e.g. rollback to v0.1: not a known-good deployment)',
  },
  {
    kind: 'unknown_action',
    label: 'Unknown actions',
    tone: 'tone-warn',
    help: 'Actions outside the catalog, refused before reaching the executor',
  },
  {
    kind: 'ticket_rejected',
    label: 'Tickets rejected',
    tone: 'tone-bad',
    help: 'Executor refused an unsigned, expired or replayed ticket',
  },
]
const KIND_META = new Map(KINDS.map((k) => [k.kind, k]))

export default function SecurityPage() {
  const events = useLiveQuery<ListResponse<SecurityEvent>>('/api/security/events?limit=200', {
    events: ['security.quarantine', 'incident.updated', 'action.executed'],
  })
  const flagged = useLiveQuery<ListResponse<IncidentSummary>>('/api/incidents?sort=opened_at&limit=200', {
    events: ['incident.created', 'incident.updated'],
  })
  const [kind, setKind] = useState<SecurityEventKind | 'all'>('all')

  const notBuilt = isNotAvailable(events.error)
  const items = events.data?.items ?? []
  const shown = kind === 'all' ? items : items.filter((e) => e.kind === kind)
  const flaggedIncidents = (flagged.data?.items ?? []).filter((i) => i.security_flag)

  return (
    <>
      <div className="page-head">
        <h1>Security</h1>
        <span className="muted">
          Telemetry is data, never instructions: suspicious lines are quarantined and every action stays inside
          the catalog and policy.
        </span>
      </div>

      <div className="kpis kpis-4">
        {KINDS.map((k) => (
          <div key={k.kind} className="kpi" title={k.help}>
            <div className="kpi-label">{k.label}</div>
            <div className="kpi-value">{events.data ? items.filter((e) => e.kind === k.kind).length : '…'}</div>
            <div className="kpi-sub">{k.help}</div>
          </div>
        ))}
      </div>

      {!notBuilt && <ErrorBanner error={events.error} />}

      <Card
        title="Security events"
        className="flush"
        actions={
          <span className="filters" role="group" aria-label="Filter by kind">
            {(['all', ...KINDS.map((k) => k.kind)] as const).map((k) => (
              <button
                key={k}
                type="button"
                className={kind === k ? 'on' : ''}
                aria-pressed={kind === k}
                onClick={() => setKind(k)}
              >
                {k === 'all' ? 'all' : (KIND_META.get(k)?.label ?? k)}
              </button>
            ))}
          </span>
        }
      >
        {notBuilt ? (
          <Empty>The security events API is not available on this brain yet (Phase 8).</Empty>
        ) : events.loading && !events.data ? (
          <div className="card-body">
            <Skeleton rows={5} />
          </div>
        ) : shown.length === 0 ? (
          <Empty>No security events. Run scenario S7 in the Chaos Lab to see the injection defence.</Empty>
        ) : (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th>When</th>
                  <th>Kind</th>
                  <th>Service</th>
                  <th>Incident</th>
                  <th>Summary</th>
                  <th>Matched rules / policy reasons</th>
                  <th title="Shown to operators only; never sent to the LLM">Excerpt (sanitized)</th>
                </tr>
              </thead>
              <tbody>
                {shown.map((e) => (
                  <tr key={e.id}>
                    <td>
                      <RelativeTime ts={e.ts} />
                      <div className="mono muted">{e.id}</div>
                    </td>
                    <td>
                      <span className={`badge ${KIND_META.get(e.kind)?.tone ?? 'tone-muted'}`}>
                        {e.kind.replaceAll('_', ' ')}
                      </span>
                    </td>
                    <td>{e.service ?? '—'}</td>
                    <td>
                      {e.incident_id ? (
                        <Link to={`/incidents/${e.incident_id}`} className="mono">
                          {e.incident_id}
                        </Link>
                      ) : (
                        '—'
                      )}
                      {e.evidence_id && <div className="mono muted">{e.evidence_id}</div>}
                    </td>
                    <td className="wrap">{e.summary}</td>
                    <td>
                      {e.matched_rules.map((r) => (
                        <span key={r} className="chip chip-bad">
                          {r}
                        </span>
                      ))}
                    </td>
                    <td className="wrap">{e.excerpt ? <code>{e.excerpt}</code> : '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <Card title="Incidents with a security flag (every action needs a human approval)" className="flush">
        {flaggedIncidents.length === 0 ? (
          <Empty>No incident contains quarantined telemetry.</Empty>
        ) : (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th>Incident</th>
                  <th>State</th>
                  <th>Root service</th>
                  <th>Opened</th>
                </tr>
              </thead>
              <tbody>
                {flaggedIncidents.map((i) => (
                  <tr key={i.id}>
                    <td>
                      <Link to={`/incidents/${i.id}`} className="mono">
                        {i.id}
                      </Link>{' '}
                      {i.title}
                    </td>
                    <td>
                      <StateBadge state={i.state} />
                    </td>
                    <td>{i.root_service ?? '—'}</td>
                    <td>
                      <RelativeTime ts={i.opened_at} />
                    </td>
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
