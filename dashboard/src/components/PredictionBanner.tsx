// Overview banner (Phase 9 item 1): every open predicted-exhaustion anomaly with a live countdown,
// e.g. "orders: predicted memory exhaustion in 3m 40s · INC-0018". Hidden when nothing is predicted.
import { Link } from 'react-router'
import type { ListResponse } from '../api/client'
import type { AnomalyItem } from '../api/insights'
import type { IncidentSummary } from '../api/types'
import { fmtDuration, humanize } from '../lib/format'
import { predictionRows, secondsUntil } from '../lib/prediction'
import { useNow } from '../lib/useNow'
import { useLiveQuery } from '../live/live'
import './insights.css'

const EVENTS = ['anomaly.new', 'incident.created', 'incident.updated'] as const

function resourceOf(explanation: string): string {
  return /memory/i.test(explanation) ? 'memory' : /disk/i.test(explanation) ? 'disk' : 'resource'
}

export function PredictionBannerView({
  anomalies,
  incidents,
  now,
}: {
  anomalies: readonly AnomalyItem[]
  incidents: readonly IncidentSummary[]
  now: number
}) {
  const rows = predictionRows(anomalies, incidents)
  if (rows.length === 0) return null
  return (
    <div className="pred-banner" role="status" data-testid="prediction-banner">
      {rows.map((r) => {
        const left = secondsUntil(r.exhaustsAt, now)
        const resource = resourceOf(r.explanation)
        return (
          <div key={r.anomalyId} className={`pred-row${r.fixing ? ' pred-fixing' : ''}`} title={r.explanation}>
            <span aria-hidden="true">{r.fixing ? '🛠' : '⏳'}</span>
            <strong>{r.service}</strong>
            {r.fixing ? (
              <span>
                pre-emptive fix {r.incidentState === 'RESOLVED' ? 'done' : 'running'}; the {resource} limit
                was predicted in <span className="pred-count">{fmtDuration(left)}</span>
              </span>
            ) : (
              <span>
                Predicted {resource} exhaustion in <span className="pred-count">{fmtDuration(left)}</span>
              </span>
            )}
            {r.incidentId && (
              <span className="muted small">
                · <Link to={`/incidents/${r.incidentId}`}>{r.incidentId}</Link>
                {r.incidentState && ` (${humanize(r.incidentState)})`}
              </span>
            )}
          </div>
        )
      })}
    </div>
  )
}

export function PredictionBanner({ incidents }: { incidents: readonly IncidentSummary[] }) {
  const q = useLiveQuery<ListResponse<AnomalyItem>>('/api/anomalies?open=true&limit=100', { events: EVENTS })
  const now = useNow(1000)
  return <PredictionBannerView anomalies={q.data?.items ?? []} incidents={incidents} now={now} />
}
