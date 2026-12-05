import { useState } from 'react'
import { ApiError, api } from '../../api/client'
import { Card, RelativeTime, TierBadge } from '../../components/ui'
import { REASON_MAX, fmtParams, pct, reasonError } from './logic'
import { SimulationDiff } from './Plans'
import type { Approval } from './types'

function approvalErrorMessage(e: unknown): string {
  if (e instanceof ApiError) {
    if (e.status === 409) return 'Already decided by someone else — refreshing.'
    if (e.status === 410) return 'This approval expired; no action will run and the incident escalates.'
    if (e.status === 403) return 'You need the operator role to decide approvals.'
    return e.message
  }
  return String(e)
}

/** Approve/Reject form; a 5–500 character reason is mandatory for both decisions. */
export function ApprovalForm({ approval, onDecided }: { approval: Approval; onDecided: () => void }) {
  const [reason, setReason] = useState('')
  const [touched, setTouched] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const invalid = reasonError(reason)

  const decide = async (decision: 'approve' | 'reject') => {
    setTouched(true)
    if (invalid) return
    setBusy(true)
    setError(null)
    try {
      await api<Approval>(`/api/approvals/${encodeURIComponent(approval.id)}`, {
        method: 'POST',
        body: { decision, reason: reason.trim() },
      })
      setReason('')
      setTouched(false)
      onDecided()
    } catch (e) {
      setError(approvalErrorMessage(e))
      if (e instanceof ApiError && (e.status === 409 || e.status === 410)) onDecided()
    } finally {
      setBusy(false)
    }
  }

  const fieldId = `reason-${approval.id}`
  return (
    <form
      className="inc-approval-form"
      onSubmit={(ev) => {
        ev.preventDefault()
        void decide('approve')
      }}
    >
      <label htmlFor={fieldId}>Reason (required)</label>
      <textarea
        id={fieldId}
        value={reason}
        maxLength={REASON_MAX}
        rows={2}
        placeholder="e.g. evidence matches deploy timing"
        onChange={(ev) => setReason(ev.target.value)}
        onBlur={() => setTouched(true)}
        aria-invalid={touched && invalid ? true : undefined}
        disabled={busy}
      />
      {touched && invalid && (
        <p className="inc-error" role="alert">
          {invalid}
        </p>
      )}
      {error && (
        <p className="inc-error" role="alert">
          {error}
        </p>
      )}
      <div className="inc-approval-buttons">
        <button type="submit" className="inc-btn inc-btn-ok" disabled={busy || invalid !== null}>
          ✓ Approve
        </button>
        <button
          type="button"
          className="inc-btn inc-btn-bad"
          disabled={busy || invalid !== null}
          onClick={() => void decide('reject')}
        >
          ✗ Reject
        </button>
      </div>
    </form>
  )
}

export function ApprovalCardView({
  approval,
  canOperate,
  onDecided,
}: {
  approval: Approval
  canOperate: boolean
  onDecided: () => void
}) {
  const c = approval.card
  return (
    <article className={`inc-approval inc-approval-${approval.status}`} data-testid={`approval-${approval.id}`}>
      <div className="inc-plan-head">
        <strong>{approval.id}</strong>
        <span className={`inc-chip inc-approval-status-${approval.status}`}>{approval.status}</span>
        <TierBadge tier={c.risk_tier} />
        {c.security_flag && <span className="inc-chip inc-chip-bad">🛡 security flag</span>}
        <span className="inc-muted inc-small">
          requested <RelativeTime ts={approval.requested_at} />
        </span>
      </div>
      <dl className="inc-card-facts">
        <dt>What</dt>
        <dd>
          <code>{c.what.action_id}</code> {fmtParams(c.what.params)}
        </dd>
        <dt>Why</dt>
        <dd>{c.why}</dd>
        <dt>Confidence</dt>
        <dd>{pct(c.confidence)}</dd>
        <dt>Blast radius</dt>
        <dd>{c.blast_radius.join(', ') || '—'}</dd>
        <dt>Expected outcome</dt>
        <dd>{c.expected_outcome}</dd>
        <dt>Rollback plan</dt>
        <dd>{c.rollback_plan}</dd>
      </dl>
      {c.evidence.length > 0 && (
        <ul className="inc-claims">
          {c.evidence.map((e) => (
            <li key={e.id} className={e.verified ? 'inc-claim inc-claim-ok' : 'inc-claim inc-claim-bad'}>
              <span className="inc-claim-mark">{e.verified ? '✓' : '✗'}</span>
              <a className="inc-ref" href={`#ev-${e.id}`}>
                {e.id}
              </a>{' '}
              {e.summary}
            </li>
          ))}
        </ul>
      )}
      <SimulationDiff simulation={c.simulation} />
      {approval.status === 'pending' ? (
        canOperate ? (
          <>
            <p className="inc-small inc-muted">
              Expires <RelativeTime ts={approval.expires_at} />
            </p>
            <ApprovalForm approval={approval} onDecided={onDecided} />
          </>
        ) : (
          <p className="inc-muted">Awaiting an operator decision (you are read-only).</p>
        )
      ) : approval.status === 'expired' ? (
        <p className="inc-decision inc-decision-bad">⌛ Expired without a decision — no action was run.</p>
      ) : (
        <p className={`inc-decision ${approval.decision === 'approve' ? 'inc-decision-ok' : 'inc-decision-bad'}`}>
          {approval.decision === 'approve' ? '✓ Approved' : '✗ Rejected'} by{' '}
          <strong>{approval.decided_by ?? 'unknown'}</strong>
          {approval.decided_at && (
            <>
              {' '}
              <RelativeTime ts={approval.decided_at} />
            </>
          )}
          {approval.reason && <span className="inc-decision-reason"> — “{approval.reason}”</span>}
        </p>
      )}
    </article>
  )
}

export function Approvals({
  approvals,
  incidentId,
  canOperate,
  onDecided,
}: {
  approvals: readonly Approval[]
  incidentId: string
  canOperate: boolean
  onDecided: () => void
}) {
  const mine = approvals.filter((a) => a.incident_id === incidentId)
  if (mine.length === 0) return null
  const pending = mine.filter((a) => a.status === 'pending').length
  return (
    <Card title={`Approvals${pending ? ` — ${pending} pending` : ''}`} className={pending ? 'inc-card-attn' : undefined}>
      {mine.map((a) => (
        <ApprovalCardView key={a.id} approval={a} canOperate={canOperate} onDecided={onDecided} />
      ))}
    </Card>
  )
}
