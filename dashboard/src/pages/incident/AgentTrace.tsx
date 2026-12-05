import { useEffect, useRef, useState } from 'react'
import type { ListResponse } from '../../api/client'
import { Card, ErrorBanner, Spinner } from '../../components/ui'
import { useLiveEvents, useLiveQuery } from '../../live/live'
import { mergeTrace, traceEventMatches } from './logic'
import type { TraceItem } from './types'

const AGENT_COLORS: Record<string, string> = {
  monitor: 'var(--muted)',
  correlator: 'var(--sev-low)',
  investigator: 'var(--accent)',
  diagnoser: 'var(--sev-medium)',
  grounding: 'var(--ok)',
  planner: 'var(--sev-high)',
  policy: 'var(--warn)',
  executor: 'var(--sev-critical)',
  verifier: 'var(--ok)',
  scribe: 'var(--muted)',
}

export function TraceList({ items }: { items: readonly TraceItem[] }) {
  if (items.length === 0) return <p className="inc-muted">No agent steps recorded yet.</p>
  return (
    <ol className="inc-trace">
      {items.map((t) => (
        <li key={t.seq} className={t.ok ? 'inc-trace-item' : 'inc-trace-item inc-trace-fail'}>
          <div className="inc-trace-head">
            <span className="inc-trace-seq">#{t.seq}</span>
            <span className="inc-trace-agent" style={{ color: AGENT_COLORS[t.agent] ?? 'var(--text)' }}>
              {t.agent}
            </span>
            <span className="inc-trace-step">{t.step}</span>
            {!t.ok && <span className="inc-chip inc-chip-bad">failed</span>}
            <span className="inc-trace-meta">
              {typeof t.duration_ms === 'number' && `${t.duration_ms} ms`}
              {t.model && ` · ${t.model}`}
              {(t.tokens_in ?? 0) + (t.tokens_out ?? 0) > 0 &&
                ` · ${(t.tokens_in ?? 0) + (t.tokens_out ?? 0)} tok`}
            </span>
          </div>
          {t.input_summary && <div className="inc-trace-io">→ {t.input_summary}</div>}
          {t.output_summary && <div className="inc-trace-io">← {t.output_summary}</div>}
        </li>
      ))}
    </ol>
  )
}

/** Live feed: the REST trace, refreshed on `agent.trace` events for this incident, plus pushed items. */
export function AgentTrace({ incidentId }: { incidentId: string }) {
  const q = useLiveQuery<ListResponse<TraceItem>>(
    `/api/incidents/${encodeURIComponent(incidentId)}/trace?limit=500`,
    { events: ['agent.trace'], filter: (m) => traceEventMatches(m, incidentId) },
  )
  // Pushed items since mount (the page remounts this per incident).
  const [live, setLive] = useState<TraceItem[]>([])
  useLiveEvents(['agent.trace'], (m) => {
    if (traceEventMatches(m, incidentId)) setLive((prev) => [...prev, m.data as TraceItem].slice(-200))
  })

  const items = mergeTrace(q.data?.items ?? [], live)
  // Follow new steps as they arrive (scroll only the feed, never the page) unless the user
  // scrolled up. The first load stays at the top, so a finished incident's trace starts at its
  // first step instead of opening scrolled past it.
  const follow = useRef(true)
  const scroller = useRef<HTMLDivElement>(null)
  const seen = useRef(0)
  useEffect(() => {
    const el = scroller.current
    if (el && follow.current && seen.current > 0 && items.length > seen.current) el.scrollTop = el.scrollHeight
    seen.current = items.length
  }, [items.length])

  return (
    <Card title={`Agent trace${items.length ? ` (${items.length})` : ''}`}>
      {q.error && <ErrorBanner error={q.error} />}
      {q.loading && !q.data ? (
        <Spinner />
      ) : (
        <div
          className="inc-trace-scroll"
          ref={scroller}
          onScroll={() => {
            const el = scroller.current
            if (el) follow.current = el.scrollHeight - el.scrollTop - el.clientHeight < 40
          }}
        >
          <TraceList items={items} />
        </div>
      )}
    </Card>
  )
}
