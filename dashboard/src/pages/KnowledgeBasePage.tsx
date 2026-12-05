import { Link } from 'react-router'
import type { ListResponse } from '../api/client'
import type { KbEntry } from '../api/types'
import { Skeleton } from '../components/Skeleton'
import { Bar, Card, Empty, ErrorBanner } from '../components/ui'
import { isNotAvailable } from '../lib/errors'
import { humanize } from '../lib/format'
import { useLiveQuery } from '../live/live'

function successRate(e: KbEntry): number | null {
  if (e.success_rate !== null && e.success_rate !== undefined) return e.success_rate
  const n = e.success_count + e.failure_count
  return n > 0 ? e.success_count / n : null
}

export default function KnowledgeBasePage() {
  const q = useLiveQuery<ListResponse<KbEntry>>('/api/kb?limit=200', {
    events: ['incident.updated'],
  })
  const notBuilt = isNotAvailable(q.error)
  const items = q.data?.items ?? []

  return (
    <>
      <div className="page-head">
        <h1>Knowledge base</h1>
        <span className="muted">
          Incident fingerprints and how well each fix worked. A new incident with similarity ≥ 0.75 shows
          &quot;Seen before&quot; and boosts the plan that worked.
        </span>
      </div>
      {!notBuilt && <ErrorBanner error={q.error} />}
      <Card title={`Fingerprints${q.data ? ` (${q.data.total})` : ''}`} className="flush">
        {notBuilt ? (
          <Empty>The knowledge base API is not available on this brain yet.</Empty>
        ) : q.loading && !q.data ? (
          <div className="card-body">
            <Skeleton rows={5} />
          </div>
        ) : items.length === 0 ? (
          <Empty>No entries yet. Entries are written when a verification finishes.</Empty>
        ) : (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th>Entry</th>
                  <th>Root service</th>
                  <th>Category</th>
                  <th>Fingerprint</th>
                  <th>Resolution</th>
                  <th style={{ width: 200 }}>Success rate</th>
                  <th className="right">RCA feedback</th>
                  <th>Last incident</th>
                </tr>
              </thead>
              <tbody>
                {items.map((e) => (
                  <tr key={e.id}>
                    <td className="mono">{e.id}</td>
                    <td>{e.root_service}</td>
                    <td>{humanize(e.category)}</td>
                    <td>
                      {e.fingerprint.signals.map((s) => (
                        <span key={s} className="chip">
                          {s}
                        </span>
                      ))}
                      {e.fingerprint.log_templates.map((t) => (
                        <span key={t} className="chip" title="Drain3 log template">
                          {t}
                        </span>
                      ))}
                      {e.fingerprint.had_recent_deploy && <span className="chip chip-bad">recent deploy</span>}
                    </td>
                    <td className="mono">{e.resolution_action_id ?? '—'}</td>
                    <td>
                      <Bar
                        value={successRate(e)}
                        label={`${e.success_count}/${e.success_count + e.failure_count}`}
                      />
                    </td>
                    <td className="right num">
                      {e.feedback ? (
                        <>
                          <span className="ok" title="thumbs up">
                            +{e.feedback.up}
                          </span>{' '}
                          <span className="bad" title="thumbs down">
                            −{e.feedback.down}
                          </span>
                        </>
                      ) : (
                        '—'
                      )}
                    </td>
                    <td>
                      {e.last_incident_id ? (
                        <Link to={`/incidents/${e.last_incident_id}`} className="mono">
                          {e.last_incident_id}
                        </Link>
                      ) : (
                        '—'
                      )}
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
