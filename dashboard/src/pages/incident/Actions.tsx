import { useState } from 'react'
import { ApiError, api } from '../../api/client'
import { Card, RelativeTime, TierBadge } from '../../components/ui'
import { REASON_MAX, fmtParams, reasonError } from './logic'
import type { Action } from './types'

function undoErrorMessage(e: unknown): string {
  if (e instanceof ApiError) {
    if (e.status === 409)
      return 'This action cannot be undone: it is not reversible or has not succeeded (it may already be undone).'
    if (e.status === 403)
      return e.code === 'policy_denied' ? `Policy denied the undo: ${e.message}` : 'You need the operator role to undo.'
    if (e.status === 503) return 'The executor is unavailable right now; try again shortly.'
    return e.message
  }
  return String(e)
}

function UndoControl({ action, onDone }: { action: Action; onDone: () => void }) {
  const [open, setOpen] = useState(false)
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const invalid = reasonError(reason)

  if (!open)
    return (
      <button type="button" className="inc-btn inc-btn-small" onClick={() => setOpen(true)}>
        ↩ Undo
      </button>
    )

  const submit = async () => {
    if (invalid) return
    setBusy(true)
    setError(null)
    try {
      await api<Action>(`/api/actions/${encodeURIComponent(action.id)}/undo`, {
        method: 'POST',
        body: { reason: reason.trim() },
      })
      setOpen(false)
      setReason('')
      onDone()
    } catch (e) {
      setError(undoErrorMessage(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <form
      className="inc-undo-form"
      onSubmit={(ev) => {
        ev.preventDefault()
        void submit()
      }}
    >
      <input
        aria-label={`Reason to undo ${action.id}`}
        placeholder="Reason (required)"
        value={reason}
        maxLength={REASON_MAX}
        onChange={(ev) => setReason(ev.target.value)}
        disabled={busy}
      />
      <button type="submit" className="inc-btn inc-btn-small inc-btn-bad" disabled={busy || invalid !== null}>
        Confirm undo
      </button>
      <button type="button" className="inc-btn inc-btn-small" onClick={() => setOpen(false)} disabled={busy}>
        Cancel
      </button>
      {error && (
        <p className="inc-error" role="alert">
          {error}
        </p>
      )}
    </form>
  )
}

export function Actions({
  actions,
  canOperate,
  onChanged,
}: {
  actions: readonly Action[]
  canOperate: boolean
  onChanged: () => void
}) {
  if (actions.length === 0) return null
  return (
    <Card title={`Actions (${actions.length})`}>
      <table className="inc-table">
        <thead>
          <tr>
            <th>ID</th>
            <th>Action</th>
            <th>Tier</th>
            <th>State</th>
            <th>Origin</th>
            <th>When</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {actions.map((a) => (
            <tr key={a.id}>
              <td>
                {a.id}
                {a.undo_of && <div className="inc-small inc-muted">undo of {a.undo_of}</div>}
              </td>
              <td>
                <code>{a.action_id}</code>
                <div className="inc-small inc-muted">{fmtParams(a.params)}</div>
              </td>
              <td>
                <TierBadge tier={a.risk_tier} />
              </td>
              <td>
                <span className={`inc-chip inc-action-${a.state}`}>{a.state}</span>
              </td>
              <td>{a.origin}</td>
              <td>{a.started_at ? <RelativeTime ts={a.started_at} /> : '—'}</td>
              <td>{canOperate && a.state === 'succeeded' && <UndoControl action={a} onDone={onChanged} />}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </Card>
  )
}
