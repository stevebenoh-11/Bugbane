import { useState } from 'react'
import { Card, RelativeTime } from '../../components/ui'
import type { Evidence } from './types'

const KIND_ICONS: Record<string, string> = {
  metric: '📈',
  log: '📜',
  event: '⚡',
  deploy: '🚀',
  graph: '🕸',
  kb: '📚',
  runbook: '📘',
}

/**
 * Evidence with kind chips. Quarantined items (suspicious instruction-like telemetry) are flagged and
 * their summary/payload are never rendered at all — only id, kind, source and the quarantine notice.
 * Nothing here uses dangerouslySetInnerHTML: every string is a React text node.
 */
export function EvidenceList({ items }: { items: readonly Evidence[] }) {
  const [filter, setFilter] = useState<string>('all')
  const kinds = [...new Set(items.map((e) => e.kind))].sort()
  const quarantined = items.filter((e) => e.quarantined).length
  const shown = items.filter((e) =>
    filter === 'all' ? true : filter === 'quarantined' ? e.quarantined : e.kind === filter,
  )

  return (
    <Card title={`Evidence (${items.length})`}>
      {items.length === 0 ? (
        <p className="inc-muted">No evidence collected yet.</p>
      ) : (
        <>
          <div className="inc-chips" role="group" aria-label="Filter evidence">
            {['all', ...kinds, ...(quarantined ? ['quarantined'] : [])].map((k) => (
              <button
                key={k}
                type="button"
                className={`inc-chip inc-chip-btn${filter === k ? ' inc-chip-active' : ''}${
                  k === 'quarantined' ? ' inc-chip-bad' : ''
                }`}
                onClick={() => setFilter(k)}
              >
                {k === 'quarantined' ? `🛡 quarantined (${quarantined})` : k}
              </button>
            ))}
          </div>
          <ul className="inc-evidence">
            {shown.map((e) => (
              <EvidenceItem key={e.id} ev={e} />
            ))}
          </ul>
        </>
      )}
    </Card>
  )
}

export function EvidenceItem({ ev }: { ev: Evidence }) {
  return (
    <li
      id={`ev-${ev.id}`}
      className={ev.quarantined ? 'inc-ev inc-ev-quarantined' : 'inc-ev'}
      data-quarantined={ev.quarantined ? 'true' : undefined}
    >
      <div className="inc-ev-head">
        <span className="inc-ev-id">{ev.id}</span>
        <span className={`inc-chip inc-kind-${ev.kind}`}>
          {KIND_ICONS[ev.kind] ?? '•'} {ev.kind}
        </span>
        {ev.quarantined && <span className="inc-chip inc-chip-bad">🛡 QUARANTINED</span>}
        <span className="inc-ev-ts">
          <RelativeTime ts={ev.captured_at} />
        </span>
      </div>
      <div className="inc-ev-source" title={ev.source}>
        {ev.source}
      </div>
      {ev.quarantined ? (
        <p className="inc-ev-withheld">
          Content withheld: suspicious instruction-like telemetry was quarantined. It was never sent to
          the LLM and every action on this incident requires approval. See the Security page.
        </p>
      ) : (
        <>
          <p className="inc-ev-summary">{ev.summary}</p>
          {ev.payload !== undefined && ev.payload !== null && (
            <details className="inc-ev-payload">
              <summary>payload</summary>
              <pre>{JSON.stringify(ev.payload, null, 2)}</pre>
            </details>
          )}
        </>
      )}
    </li>
  )
}
