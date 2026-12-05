import { Link } from 'react-router'
import type { ListResponse } from '../api/client'
import type { Approval } from '../api/types'
import { ApprovalCard } from '../components/ApprovalCard'
import { Skeleton } from '../components/Skeleton'
import { Card, Empty, ErrorBanner, RelativeTime } from '../components/ui'
import { useLiveQuery } from '../live/live'

const EVENTS = ['approval.requested', 'incident.updated', 'action.executed'] as const

export default function ApprovalsPage() {
  const pending = useLiveQuery<ListResponse<Approval>>('/api/approvals?pending=true&limit=100', {
    events: EVENTS,
  })
  const decided = useLiveQuery<ListResponse<Approval>>('/api/approvals?pending=false&limit=20', {
    events: EVENTS,
  })
  const handleDecided = () => {
    pending.reload()
    decided.reload()
  }
  const items = pending.data?.items ?? []

  return (
    <>
      <div className="page-head">
        <h1>Approvals</h1>
        <span className="muted">
          T2 actions and anything with quarantined evidence wait here; unanswered approvals expire after 10 min
          and the incident escalates.
        </span>
      </div>
      <ErrorBanner error={pending.error} />
      {pending.loading && !pending.data ? (
        <Card title="Pending">
          <Skeleton rows={6} />
        </Card>
      ) : items.length === 0 ? (
        <Card title="Pending">
          <Empty>Nothing waits for a decision.</Empty>
        </Card>
      ) : (
        items.map((a) => <ApprovalCard key={a.id} approval={a} onDecided={handleDecided} />)
      )}

      <Card title="Recent decisions" className="flush">
        {(decided.data?.items.length ?? 0) === 0 ? (
          <Empty>No decided approvals yet.</Empty>
        ) : (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th>Approval</th>
                  <th>Incident</th>
                  <th>Action</th>
                  <th>Outcome</th>
                  <th>By</th>
                  <th>Reason</th>
                  <th>When</th>
                </tr>
              </thead>
              <tbody>
                {decided.data?.items.map((a) => (
                  <tr key={a.id}>
                    <td className="mono">{a.id}</td>
                    <td>
                      <Link to={`/incidents/${a.incident_id}`} className="mono">
                        {a.incident_id}
                      </Link>
                    </td>
                    <td className="mono">{a.card.what.action_id}</td>
                    <td>
                      <span
                        className={`badge ${a.status === 'approved' ? 'tone-ok' : a.status === 'rejected' ? 'tone-bad' : 'tone-muted'}`}
                      >
                        {a.status}
                      </span>
                    </td>
                    <td>{a.decided_by ?? '—'}</td>
                    <td className="wrap">{a.reason ?? '—'}</td>
                    <td>
                      <RelativeTime ts={a.decided_at ?? a.expires_at} />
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
