import { useState } from 'react'
import { Link } from 'react-router'
import { ApiError, api } from '../../api/client'
import { Card, RelativeTime } from '../../components/ui'
import { pct } from './logic'
import type { Feedback, IncidentDetail, KbMatch } from './types'

export function KbCallout({ match }: { match: KbMatch }) {
  return (
    <div className="inc-callout inc-callout-kb" data-testid="kb-callout">
      <div className="inc-kb-title">📚 {match.label}</div>
      <div className="inc-small inc-muted">
        similarity {pct(match.similarity)} · {match.entry_id} · success {match.success_count}/
        {match.success_count + match.failure_count}
        {match.incident_id && (
          <>
            {' · '}
            <Link to={`/incidents/${encodeURIComponent(match.incident_id)}`}>open {match.incident_id}</Link>
          </>
        )}
      </div>
    </div>
  )
}

export function CostCard({ incident }: { incident: IncidentDetail }) {
  return (
    <Card title="AI cost">
      <dl className="inc-facts inc-facts-tight">
        <div>
          <dt>Tokens</dt>
          <dd>{(incident.tokens_used ?? 0).toLocaleString()}</dd>
        </div>
        <div>
          <dt>LLM cost</dt>
          <dd>${(incident.llm_cost_usd ?? 0).toFixed(3)}</dd>
        </div>
        <div>
          <dt>Attempts</dt>
          <dd>{incident.attempts ?? 0}</dd>
        </div>
      </dl>
      {incident.degraded_mode && <p className="inc-small inc-muted">Degraded mode: deterministic fallback, no LLM spend.</p>}
    </Card>
  )
}

export function FeedbackCard({
  incidentId,
  feedback,
  canOperate,
  onSaved,
}: {
  incidentId: string
  feedback?: Feedback | null
  canOperate: boolean
  onSaved: () => void
}) {
  const [comment, setComment] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const rating = feedback?.rating ?? null

  const send = async (r: 'up' | 'down') => {
    setBusy(true)
    setError(null)
    try {
      const body: { rating: 'up' | 'down'; comment?: string } = { rating: r }
      if (comment.trim()) body.comment = comment.trim()
      await api<Feedback>(`/api/incidents/${encodeURIComponent(incidentId)}/feedback`, { method: 'POST', body })
      setComment('')
      onSaved()
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card title="Was the RCA right?">
      {rating && (
        <p className="inc-small">
          Rated {rating === 'up' ? '👍' : '👎'}
          {feedback?.by && <> by {feedback.by}</>}
          {feedback?.at && (
            <>
              {' '}
              <RelativeTime ts={feedback.at} />
            </>
          )}
          {feedback?.comment && <> — “{feedback.comment}”</>}
        </p>
      )}
      {canOperate ? (
        <div className="inc-feedback">
          <input
            aria-label="Feedback comment"
            placeholder="Comment (optional)"
            value={comment}
            maxLength={500}
            onChange={(e) => setComment(e.target.value)}
            disabled={busy}
          />
          <button
            type="button"
            className={`inc-btn${rating === 'up' ? ' inc-btn-active' : ''}`}
            aria-label="Thumbs up"
            onClick={() => void send('up')}
            disabled={busy}
          >
            👍
          </button>
          <button
            type="button"
            className={`inc-btn${rating === 'down' ? ' inc-btn-active' : ''}`}
            aria-label="Thumbs down"
            onClick={() => void send('down')}
            disabled={busy}
          >
            👎
          </button>
        </div>
      ) : (
        !rating && <p className="inc-muted inc-small">No feedback yet.</p>
      )}
      {error && (
        <p className="inc-error" role="alert">
          {error}
        </p>
      )}
    </Card>
  )
}
