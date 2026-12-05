// Approval card (G8: no rubber-stamping): what / why / evidence / confidence / blast radius / expected
// outcome / rollback plan / dry-run simulation, plus Approve/Reject with a required reason.
import { useState } from 'react'
import { Link } from 'react-router'
import { api } from '../api/client'
import type { Approval } from '../api/types'
import { useAuth } from '../auth/auth'
import { REASON_MAX, decisionErrorMessage, isExpired, validateReason, type Decision } from '../lib/approval'
import { fmtCountdown } from '../lib/format'
import { useNow } from '../lib/useNow'
import { Bar, Card, RelativeTime, TierBadge } from './ui'

function fmtValue(v: unknown): string {
  if (v === null || v === undefined) return '—'
  return typeof v === 'string' ? v : JSON.stringify(v)
}

function Params({ params }: { params: Record<string, unknown> }) {
  const entries = Object.entries(params)
  if (entries.length === 0) return null
  return (
    <span>
      {entries.map(([k, v]) => (
        <span key={k} className="chip">
          {k}={fmtValue(v)}
        </span>
      ))}
    </span>
  )
}

type DecisionFormProps = { approval: Approval; expired: boolean; onDecided?: (a: Approval) => void }

export function DecisionForm({ approval, expired, onDecided }: DecisionFormProps) {
  const { can } = useAuth()
  const [reason, setReason] = useState('')
  const [touched, setTouched] = useState(false)
  const [busy, setBusy] = useState<Decision | null>(null)
  const [error, setError] = useState<string | null>(null)

  if (!can('operator')) {
    return <p className="muted small">Read-only: an operator or admin decides approvals.</p>
  }

  const validation = validateReason(reason)
  const handleDecide = async (decision: Decision) => {
    setTouched(true)
    if (validation) return
    setBusy(decision)
    setError(null)
    try {
      const updated = await api<Approval>(`/api/approvals/${approval.id}`, {
        body: { decision, reason: reason.trim() },
      })
      setReason('')
      setTouched(false)
      onDecided?.(updated)
    } catch (e) {
      setError(decisionErrorMessage(e))
    } finally {
      setBusy(null)
    }
  }

  const disabled = expired || busy !== null
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
      <label className="field">
        Reason (required, {REASON_MAX} chars max)
        <textarea
          value={reason}
          maxLength={REASON_MAX + 50}
          placeholder="e.g. deploy timing matches the error spike in EV-0041"
          onChange={(e) => setReason(e.target.value)}
          onBlur={() => setTouched(true)}
          disabled={expired}
          aria-invalid={touched && validation !== null}
        />
      </label>
      <div className="field-error" role="alert">
        {(touched && validation) || error}
      </div>
      <div className="form-row">
        <button
          type="button"
          className="btn btn-ok"
          disabled={disabled}
          onClick={() => void handleDecide('approve')}
        >
          {busy === 'approve' ? 'Approving…' : 'Approve'}
        </button>
        <button
          type="button"
          className="btn btn-danger"
          disabled={disabled}
          onClick={() => void handleDecide('reject')}
        >
          {busy === 'reject' ? 'Rejecting…' : 'Reject'}
        </button>
        <span className="muted small">{reason.trim().length}/{REASON_MAX}</span>
      </div>
    </div>
  )
}

type Props = { approval: Approval; onDecided?: (a: Approval) => void }

export function ApprovalCard({ approval, onDecided }: Props) {
  const now = useNow(1000)
  const { card } = approval
  const pending = approval.status === 'pending'
  const expired = approval.status === 'expired' || (pending && isExpired(approval.expires_at, now))
  const changes = card.simulation?.changes ?? []
  const warnings = card.simulation?.warnings ?? []

  const title = (
    <>
      <span className="mono" style={{ color: 'var(--text)' }}>
        {approval.id}
      </span>{' '}
      · <span className="mono">{card.what.action_id}</span> ·{' '}
      <Link to={`/incidents/${approval.incident_id}`}>{approval.incident_id}</Link>
    </>
  )
  const actions = pending ? (
    <span className={`countdown ${expired ? 'bad' : 'warn'}`} title={`Expires ${approval.expires_at}`}>
      {expired ? 'expired' : `expires in ${fmtCountdown(approval.expires_at, now)}`}
    </span>
  ) : (
    <span className={`badge ${approval.status === 'approved' ? 'tone-ok' : 'tone-bad'}`}>{approval.status}</span>
  )

  return (
    <Card title={title} actions={actions}>
      {card.security_flag && (
        <div className="banner banner-bad" style={{ marginBottom: 12 }}>
          <strong>SECURITY FLAG</strong>
          <span>
            This incident contains quarantined telemetry, so every action needs approval. Check the evidence
            yourself.
          </span>
        </div>
      )}
      <div className="approval">
        <dl className="kv">
          <dt>What</dt>
          <dd>
            <code>{card.what.action_id}</code> <TierBadge tier={card.risk_tier} />{' '}
            <Params params={card.what.params} />
          </dd>
          <dt>Why</dt>
          <dd>{card.why}</dd>
          <dt>Evidence</dt>
          <dd>
            {card.evidence.length === 0 ? (
              <span className="muted">none cited</span>
            ) : (
              <ul className="list-plain">
                {card.evidence.map((ev) => (
                  <li key={ev.id}>
                    <span className={ev.verified ? 'ok' : 'bad'} title={ev.verified ? 'verified' : 'not verified'}>
                      {ev.verified ? '✓' : '✗'}
                    </span>{' '}
                    <span className="mono">{ev.id}</span> {ev.summary}
                  </li>
                ))}
              </ul>
            )}
          </dd>
          <dt>Confidence</dt>
          <dd style={{ maxWidth: 260 }}>
            <Bar value={card.confidence} />
          </dd>
          <dt>Blast radius</dt>
          <dd>
            {card.blast_radius.length === 0
              ? '—'
              : card.blast_radius.map((s) => (
                  <span key={s} className="chip">
                    {s}
                  </span>
                ))}
          </dd>
          <dt>Expected outcome</dt>
          <dd>{card.expected_outcome}</dd>
          <dt>Rollback plan</dt>
          <dd>{card.rollback_plan}</dd>
          <dt>Dry run</dt>
          <dd>
            {changes.length === 0 ? (
              <span className="muted">no simulated changes</span>
            ) : (
              <table className="table">
                <thead>
                  <tr>
                    <th>Target</th>
                    <th>Field</th>
                    <th>Before</th>
                    <th>After</th>
                  </tr>
                </thead>
                <tbody>
                  {changes.map((c, idx) => (
                    <tr key={`${c.target}-${c.field}-${idx}`}>
                      <td className="mono">{c.target}</td>
                      <td>{c.field}</td>
                      <td className="mono bad">{fmtValue(c.before)}</td>
                      <td className="mono ok">{fmtValue(c.after)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            {warnings.map((w) => (
              <div key={w} className="warn small">
                {w}
              </div>
            ))}
          </dd>
        </dl>
        <div>
          <div className="muted small" style={{ marginBottom: 8 }}>
            Requested <RelativeTime ts={approval.requested_at} />
          </div>
          {pending ? (
            <DecisionForm approval={approval} expired={expired} onDecided={onDecided} />
          ) : (
            <dl className="kv">
              <dt>Decision</dt>
              <dd>{approval.decision ?? approval.status}</dd>
              <dt>By</dt>
              <dd>{approval.decided_by ?? '—'}</dd>
              <dt>When</dt>
              <dd>
                <RelativeTime ts={approval.decided_at} />
              </dd>
              <dt>Reason</dt>
              <dd>{approval.reason ?? '—'}</dd>
            </dl>
          )}
        </div>
      </div>
    </Card>
  )
}
