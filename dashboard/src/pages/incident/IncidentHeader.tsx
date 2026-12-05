import { useState } from 'react'
import { ApiError, download } from '../../api/client'
import { RelativeTime, SeverityBadge, StateBadge, fmtDuration } from '../../components/ui'
import { pct } from './logic'
import type { IncidentDetail } from './types'

function dur(s: number | null | undefined): string {
  return typeof s === 'number' ? fmtDuration(s) : '—'
}

export function IncidentHeader({ incident }: { incident: IncidentDetail }) {
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)

  const onDownload = async () => {
    setBusy(true)
    setErr(null)
    try {
      await download(`/api/incidents/${encodeURIComponent(incident.id)}/report.md`, `${incident.id}.md`)
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  const breakdown = incident.priority_breakdown
    ? Object.entries(incident.priority_breakdown)
        .map(([k, v]) => `${k}: ${v}`)
        .join('\n')
    : undefined

  return (
    <header className="inc-header" data-testid="incident-header">
      <div className="inc-header-top">
        <div className="inc-header-title">
          <span className="inc-id">{incident.id}</span>
          <h1>{incident.title}</h1>
        </div>
        <div className="inc-header-actions">
          <button type="button" className="inc-btn" onClick={() => void onDownload()} disabled={busy}>
            {busy ? 'Preparing…' : '⬇ Download report'}
          </button>
        </div>
      </div>
      <div className="inc-header-badges">
        <SeverityBadge severity={incident.severity} />
        <StateBadge state={incident.state} />
        {incident.degraded_mode && (
          <span className="inc-flag inc-flag-warn" title="LLM unavailable: deterministic fallback RCA">
            DEGRADED MODE
          </span>
        )}
        {incident.security_flag && (
          <span
            className="inc-flag inc-flag-bad"
            title="Evidence contains quarantined telemetry: every action needs approval"
          >
            🛡 SECURITY FLAG
          </span>
        )}
      </div>
      <dl className="inc-facts">
        <div>
          <dt>Root service</dt>
          <dd>{incident.root_service ?? '—'}</dd>
        </div>
        <div>
          <dt>Category</dt>
          <dd>{incident.category ?? '—'}</dd>
        </div>
        <div>
          <dt>Confidence</dt>
          <dd>{pct(incident.confidence)}</dd>
        </div>
        <div title={breakdown}>
          <dt>Priority</dt>
          <dd>{incident.priority_score ?? '—'}</dd>
        </div>
        <div>
          <dt>MTTD</dt>
          <dd>{dur(incident.mttd_s)}</dd>
        </div>
        <div>
          <dt>MTTR</dt>
          <dd>{dur(incident.mttr_s)}</dd>
        </div>
        <div>
          <dt>Opened</dt>
          <dd>
            <RelativeTime ts={incident.opened_at} />
          </dd>
        </div>
        {incident.affected_services && incident.affected_services.length > 0 && (
          <div>
            <dt>Affected</dt>
            <dd>{incident.affected_services.join(', ')}</dd>
          </div>
        )}
      </dl>
      {err && (
        <p className="inc-error" role="alert">
          Report download failed: {err}
        </p>
      )}
    </header>
  )
}
